"""限定两本补充手册的校验和增量入库。在 rag 下运行 python -m supplements.sync [--apply]。"""
from __future__ import annotations

import argparse
from pathlib import Path

from indexer.config import SUPPLEMENT_BOOKS, settings
from indexer.exercise import split_fields
from indexer.main import KnowledgeIndexer

FIELDS = {"purpose", "equipment", "focus", "stages", "requirements", "start", "steps", "tips", "safety", "variants"}


def check(indexer: KnowledgeIndexer) -> dict[str, str]:
    names = {}
    for prefix, (filename, count) in SUPPLEMENT_BOOKS.items():
        doc, chunks = indexer.parse_and_chunk(indexer.base_dir / filename)
        source = Path(__file__).with_name(f"{prefix}.txt").read_text(encoding="utf-8").strip().split("\n\n")
        if doc.exercise_prefix != prefix or len(chunks) != count or len(source) != count:
            raise ValueError(f"{filename} 的规则、源文件或切片数不符")
        for number, (chunk, entry) in enumerate(zip(chunks, source), 1):
            code = f"{prefix}{number:03d}"
            title, body = entry.split("\n", 1)
            meta = chunk.meta
            if (chunk.kind != "exercise" or meta["code"] != code or meta["group"] != "单人"
                    or chunk.page_start != number or chunk.page_end != number
                    or title != f"练习{number}：{meta['name']}" or meta["name"] in names.values()
                    or FIELDS != meta["fields"].keys() or meta["fields"] != split_fields(body)
                    or not meta.get("stages") or meta["category"] == "综合"):
                raise ValueError(f"{code} 的字段与源文件不符，请核对该页")
            gear = meta["fields"]["equipment"]
            if meta["equipment"] != ([] if gear == "无" else gear.split("、")):
                raise ValueError(f"{code} 器材解析不完整")
            names[code] = meta["name"]
    return names


def sync(indexer: KnowledgeIndexer, names: dict[str, str]) -> None:
    if not indexer.settings.embedding_api_key:
        raise SystemExit("缺少 EMBEDDING_API_KEY，未写入 Milvus。")
    store = indexer.store
    store.require_current()
    paths = [indexer.base_dir / name for name, _ in SUPPLEMENT_BOOKS.values()]
    targets = {indexer.rel_path(path) for path in paths}

    def rows():
        return store.client.query(store.collection, filter='chunk_type == "exercise"',
                                  output_fields=["meta", "doc_path_name"], limit=16384, consistency_level="Strong")

    for row in rows():
        if row["doc_path_name"] not in targets:
            meta = row["meta"]
            if meta.get("code") in names or meta.get("name") in names.values():
                raise ValueError(f"其他手册有同编号或同名动作，请先核对：{meta['code']} {meta['name']}")
    if indexer.sync(paths, force=False, prune=False):
        raise SystemExit("有手册写入失败，详见入库日志。")
    saved = [row["meta"] for row in rows() if row["doc_path_name"] in targets]
    if len(saved) != len(names) or {m["code"]: m["name"] for m in saved} != names:
        raise RuntimeError("Milvus 回读的动作编号或名称不符")
    print(f"已从 Milvus 回读并核对 {len(saved)} 个动作。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="检查重名、增量写入并回读验证")
    args = parser.parse_args()
    indexer = KnowledgeIndexer(settings)
    names = check(indexer)
    print(f"通过本地校验，共 {len(names)} 个动作。")
    if args.apply:
        sync(indexer, names)
