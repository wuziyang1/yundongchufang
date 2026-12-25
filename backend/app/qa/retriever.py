"""混合检索：向量相似度 + BM25 关键词两路召回，合并后由重排模型逐条把关。

1. 两路召回取并集。知识库里有英文文献，向量查询另带一条英文句。
2. 过滤：只取正文与普通表格，且文档适用于提问者的学段。评分表（lookup）切片是成片的界值数字，
   会淹没召回、模型也容易读错行，不参与问答检索；动作条目（exercise）只在用户明确要找练习动作时
   追加一路，并限制最终占比。
3. 把关：候选交给重排模型打分，原始分低于阈值的丢弃。全部被丢弃说明知识库里没有针对性资料，
   如实返回空结果，由上层告诉模型「没有直接依据」，而不是塞几段沾边的内容充数。
   打分时问句与切片语言要一致（中文切片对中文问句，英文切片对英文问句）：把中英文拼成一个问句
   会让所有候选的原始分整体抬高 2～3 分，「库里没有」的问题也能过线；只用中文问句则英文切片偏低。
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.services.kb import exercises as exercise_catalog, rerank, store
from app.services.kb.store import KnowledgeBaseUnavailable

_DENSE_LIMIT = 12
_KEYWORD_LIMIT = 8
# 每条向量查询取前 10 进候选池，关键词取前 8
_DENSE_POOL = 10
_EXERCISE_LIMIT = 6
MAX_HITS = 5
_MAX_EXERCISE_HITS = 2
# 摘录正文的字符上限（切片本身约 600 折算字数，英文约 1800 字符）
_EXCERPT_MAX_CHARS = 2200

_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[一-鿿]")

# 前端的三个学段 → 入库时登记的四个学段
STAGES = {
    "primary": ["小学低年级", "小学高年级"],
    "junior": ["初中"],
    "senior": ["高中"],
}


@dataclass
class Hit:
    chunk_id: int
    score: float  # 把关所用的分数：重排原始分，或向量相似度（hybrid / dense）
    doc_title: str
    doc_kind: str
    section: str
    page_start: int
    page_end: int
    chunk_type: str
    content: str

    @property
    def pages(self) -> str:
        return f"{self.page_start}" if self.page_end == self.page_start else f"{self.page_start}-{self.page_end}"


@dataclass
class Retrieval:
    hits: list[Hit] = field(default_factory=list)
    top_score: float | None = None  # 候选中的最高分（未达阈值时也记录，便于标定阈值）
    mode: str = ""  # rerank / hybrid（向量把关 + 归一化重排否决）/ dense
    candidates: int = 0
    # 全部候选及其得分（按分数降序），仅供标定脚本查看
    scored: list[Hit] = field(default_factory=list)


def _stage_filter(stage: str) -> str:
    names = ", ".join(store.quote(name) for name in STAGES.get(stage, [stage]))
    return f"array_contains_any(stages, [{names}])"


def _to_hit(row: dict[str, Any], score: float) -> Hit:
    content = " ".join(str(row.get("content") or "").split())
    return Hit(
        chunk_id=row["id"],
        score=round(score, 3),
        doc_title=row.get("doc_title", ""),
        doc_kind=row.get("doc_kind", ""),
        section=row.get("section", ""),
        page_start=row.get("page_start", 0),
        page_end=row.get("page_end", 0),
        chunk_type=row.get("chunk_type", "text"),
        content=content[:_EXCERPT_MAX_CHARS],
    )


def _is_english(text: str) -> bool:
    letters = len(_LATIN_RE.findall(text))
    return letters > 2 * len(_CJK_RE.findall(text))


def _rerank(rows: list[dict[str, Any]], question: str, english: str) -> list[float] | None:
    """按切片语言选问句打分：中文切片对中文问句，英文切片对英文问句。重排不可用返回 None。"""
    contents = [str(row.get("content") or "") for row in rows]
    english_rows = [index for index, content in enumerate(contents) if english and _is_english(content)]
    english_set = set(english_rows)
    chinese_rows = [index for index in range(len(rows)) if index not in english_set]

    result = [0.0] * len(rows)
    for indexes, query in ((chinese_rows, question), (english_rows, english)):
        if not indexes:
            continue
        scores = rerank.scores(query, [contents[index] for index in indexes])
        if scores is None:
            return None
        for index, score in zip(indexes, scores):
            result[index] = score
    return result


def retrieve(
    question: str,
    *,
    stage: str,
    english: str = "",
    keywords: str = "",
    want_exercises: bool = False,
    environment: dict | None = None,
) -> Retrieval:
    """同步执行一次完整检索；知识库不可用抛 KnowledgeBaseUnavailable。"""
    stage_expr = _stage_filter(stage)
    expression = f'chunk_type in ["text", "table"] and {stage_expr}'

    dense_queries = [question] + ([english] if english else [])
    pool: dict[int, dict[str, Any]] = {}
    for hits in store.dense_search(dense_queries, filter=expression, limit=_DENSE_LIMIT):
        for hit in hits[:_DENSE_POOL]:
            row = pool.setdefault(hit["id"], {**hit, "dense_score": hit["score"]})
            row["dense_score"] = max(row["dense_score"], hit["score"])

    if keywords.strip():
        for hits in store.keyword_search([keywords], filter=expression, limit=_KEYWORD_LIMIT):
            for hit in hits:
                pool.setdefault(hit["id"], {**hit, "dense_score": None})

    if want_exercises:
        exercise_expr = f'chunk_type == "exercise" and {stage_expr}'
        equipment = set((environment or {}).get("equipment") or [])
        allowed = {item.code for item in exercise_catalog.candidates(stage, environment)
                   if set(item.equipment).issubset(equipment)}
        for hits in store.dense_search([question], filter=exercise_expr, limit=_EXERCISE_LIMIT,
                                       output_fields=[*store.CHUNK_FIELDS, "meta"]):
            for hit in hits:
                if (hit.get("meta") or {}).get("code") in allowed:
                    pool.setdefault(hit["id"], {**hit, "dense_score": hit["score"]})

    result = Retrieval(candidates=len(pool))
    rows = list(pool.values())
    if not rows:
        return result

    reranked = _rerank(rows, question, english)
    vetoed: set[int] = set()
    if reranked is not None and settings.rerank_score_scale != "normalized":
        result.mode = "rerank"
        scored = sorted(zip(rows, reranked), key=lambda pair: pair[1], reverse=True)
        threshold = settings.kb_rerank_min_score
    else:
        # 按向量相似度排序与把关；仅被关键词召回、没有相似度的候选不参与。
        # 只有归一化重排分时（hybrid），重排分不到 NORMALIZED_PASS 的候选一票否决
        if reranked is not None:
            result.mode = "hybrid"
            vetoed = {row["id"] for row, score in zip(rows, reranked) if score < rerank.NORMALIZED_PASS}
        else:
            result.mode = "dense"
        scored = sorted(
            ((row, row["dense_score"]) for row in rows if row.get("dense_score") is not None),
            key=lambda pair: pair[1],
            reverse=True,
        )
        threshold = settings.kb_dense_min_score

    result.scored = [_to_hit(row, score) for row, score in scored]
    if result.scored:
        result.top_score = result.scored[0].score

    exercises = 0
    eligible_exercise = None
    for hit in result.scored:
        if hit.score < threshold:
            break
        if hit.chunk_id in vetoed:
            continue
        if hit.chunk_type == "exercise":
            if eligible_exercise is None:
                eligible_exercise = hit
            if exercises >= _MAX_EXERCISE_HITS:
                continue
            exercises += 1
        if len(result.hits) < MAX_HITS:
            result.hits.append(hit)
    # 有合格动作时保留一个位置，避免全部被一般说明挤掉。
    if eligible_exercise and eligible_exercise not in result.hits:
        result.hits[-1] = eligible_exercise
    return result


async def search(
    question: str,
    *,
    stage: str,
    english: str = "",
    keywords: str = "",
    want_exercises: bool = False,
    environment: dict | None = None,
) -> Retrieval:
    """在线程里检索并加总超时。超时或知识库不可用抛 KnowledgeBaseUnavailable。"""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                retrieve,
                question,
                stage=stage,
                english=english,
                keywords=keywords,
                want_exercises=want_exercises,
                environment=environment,
            ),
            timeout=settings.kb_timeout,
        )
    except asyncio.TimeoutError as exc:
        raise KnowledgeBaseUnavailable(f"知识库检索超时（>{settings.kb_timeout:g} 秒）") from exc
