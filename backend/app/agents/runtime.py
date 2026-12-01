"""agent 运行器：一次「调模型 → 取出 JSON → 校验 → 不过就带着问题清单修改」的循环。

每个 agent 只做这一件事，差别在系统指令、输入材料与校验函数。运行器负责：
- 流式调用模型，把思考过程与输出进度转成事件交给上层；
- 输出被截断、无法解析、校验不过时，带着上一次的输出与问题清单再试，最多 MAX_ATTEMPTS 次；
- 模型服务本身报错（限流、额度用尽、鉴权失败、超时）立即停止，换个说法重试没有意义；
- 记下每次运行的次数、耗时与没能修复的问题，随处方留档。

校验函数返回 rules.Check：problems 为空表示通过；fatal 表示结构不可用。试完仍有问题时，
结构可用的取问题最少的一次输出继续往下走，问题由上层记入处方；结构不可用的终止整个流程。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from app.agents.rules import Check
from app.llm.provider import LLMError, LLMServiceError, LLMTruncatedError, extract_json, get_provider

MAX_ATTEMPTS = 3
# 一份处方的模型调用总数上限：正常 5—6 次，各步都反复修改时也不让它无限试下去
MAX_CALLS = 14


@dataclass(frozen=True)
class Agent:
    key: str  # 事件与留档里的标识
    name: str  # 页面上的叫法，如「方案规划」
    product: str  # 它产出的东西，页面显示「正在写入…」时用
    system: str


class CallBudget:
    """一份处方共用的模型调用次数。"""

    def __init__(self, limit: int = MAX_CALLS) -> None:
        self.limit = limit
        self.used = 0

    def spend(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


def _repair_prompt(base: str, previous: str, problems: list[str]) -> str:
    return (
        f"{base}\n\n"
        "你上一次的输出：\n"
        f"{previous}\n\n"
        "上面的输出存在以下问题。请只修正这些问题，其余内容保持不变，重新输出完整 JSON：\n"
        + "\n".join(f"- {problem}" for problem in problems)
    )


def _reparse_prompt(base: str, error: str) -> str:
    return f"{base}\n\n上一次的输出无法解析为 JSON（{error}）。请重新输出，只输出一个完整的 JSON 对象。"


def _concise_prompt(base: str) -> str:
    """上一次输出被长度限制截断时使用：同样的任务，但强制压缩表述。"""
    return (
        f"{base}\n\n"
        "上一次输出因过长被截断，导致 JSON 不完整。请重新输出，并大幅压缩表述："
        "各段说明文字控制在 40 字以内，没有必要的备注留空串；优先保证 JSON 完整可解析。"
    )


class AgentRun:
    """一个 agent 的一次运行。迭代 stream() 得到事件，结束后从属性上取结果。"""

    def __init__(
        self,
        agent: Agent,
        prompt: str,
        *,
        check: Callable[[dict[str, Any]], Check],
        mock: Callable[[], dict[str, Any]],
        budget: CallBudget,
        label: str = "",
    ) -> None:
        self.agent = agent
        self.prompt = prompt
        self.check = check
        self.mock = mock
        self.budget = budget
        self.label = label  # 同一个 agent 多次运行时的区分，如「第 3 周」
        self.payload: dict[str, Any] | None = None
        self.problems: list[str] = []  # 试完仍没修好的问题
        self.error = ""  # 非空表示这一步没有得到可用的结果
        self.service_error = False  # 模型服务本身报错：后面的步骤也不必再调
        self.attempts = 0
        self.seconds = 0.0
        self.chars = 0

    @property
    def title(self) -> str:
        return f"{self.agent.name}（{self.label}）" if self.label else self.agent.name

    def _event(self, state: str, **extra: Any) -> tuple[str, dict[str, Any]]:
        return ("agent", {"key": self.agent.key, "name": self.agent.name, "label": self.label, "state": state, **extra})

    def trace(self) -> dict[str, Any]:
        """随处方留档的运行记录。"""
        return {
            "agent": self.agent.key,
            "name": self.title,
            "attempts": self.attempts,
            "seconds": round(self.seconds, 1),
            "output_chars": self.chars,
            "problems": self.problems or ([self.error] if self.error else []),
        }

    async def stream(self) -> AsyncIterator[tuple[str, Any]]:
        """产出 ("agent", 状态) / ("thinking", 片段) / ("token", 片段)。"""
        provider = get_provider()
        started = time.monotonic()
        yield self._event("start")

        prompt = self.prompt
        best: tuple[Check, dict[str, Any]] | None = None
        problems: list[str] = []
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if not self.budget.spend():
                problems = [f"模型调用次数已达上限（{self.budget.limit} 次）"]
                break
            self.attempts = attempt
            if attempt > 1:
                yield self._event("retry", attempt=attempt, problems=problems)

            buffer: list[str] = []
            try:
                async for kind, chunk in provider.stream(self.agent.system, prompt, mock=self.mock):
                    if kind == "thinking":
                        yield ("thinking", {"agent": self.agent.key, "name": self.title, "text": chunk})
                    else:
                        buffer.append(chunk)
                        yield ("token", {"agent": self.agent.key, "name": self.agent.product, "text": chunk})
                raw = "".join(buffer)
                self.chars += len(raw)
                payload = extract_json(raw)
            except LLMTruncatedError as exc:
                # 截断与「内容不合规」是两类问题：截断要压缩表述，不合规要带问题清单修改
                problems = [str(exc)]
                prompt = _concise_prompt(self.prompt)
                continue
            except LLMServiceError as exc:
                self.error = f"{self.title}失败：{exc}"
                self.service_error = True
                break
            except LLMError as exc:
                problems = [str(exc)]
                prompt = _reparse_prompt(self.prompt, str(exc))
                continue

            result = self.check(payload)
            if best is None or (result.fatal, len(result.problems)) <= (best[0].fatal, len(best[0].problems)):
                best = (result, payload)
            if not result.problems:
                break
            problems = result.problems
            prompt = _repair_prompt(self.prompt, raw, problems)

        self.seconds = time.monotonic() - started
        if not self.error:
            if best is None:
                self.error = f"{self.title}没有得到可用的输出：{'；'.join(problems)}"
            elif best[0].fatal:
                self.error = f"{self.title}的输出未通过校验：{'；'.join(best[0].problems)}"
            else:
                self.payload, self.problems = best[1], best[0].problems

        if self.error:
            yield self._event("failed", message=self.error, attempts=self.attempts, seconds=round(self.seconds, 1))
        else:
            yield self._event(
                "done", attempts=self.attempts, seconds=round(self.seconds, 1), problems=self.problems
            )
