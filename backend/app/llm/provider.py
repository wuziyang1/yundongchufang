"""LLM 接入层。

对外只暴露 complete 与 stream 两个方法，业务代码不感知具体供应商。
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.config import settings

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class LLMError(RuntimeError):
    pass


class LLMTruncatedError(LLMError):
    """输出不完整：被 max_tokens 截断，或模型自行在 JSON 写完前停止。

    与"模型乱写"不同：输出不完整时前半段通常是合法 JSON，重试要让模型精简表述，
    而不是原样重复请求。上游未必把提前终止报成 max_tokens，因此除了看终止原因，
    也按括号是否闭合来判定。
    """


class LLMServiceError(LLMError):
    """模型服务本身报错：限流、额度用尽、鉴权失败、连不上、超时。换个说法重试没有意义。"""


def _service_error(exc: Exception) -> LLMServiceError:
    """把 SDK 抛出的接口错误整理成一句能直接给使用者看的话。"""
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    detail = ""
    if isinstance(body, dict):
        error = body.get("error")
        detail = str((error.get("message") if isinstance(error, dict) else error) or body.get("message") or "")
    detail = detail or str(exc)

    if status == 429:
        head = "模型服务限流或额度已用尽"
    elif status in (401, 403):
        head = "模型服务鉴权失败，请检查密钥"
    elif status is not None:
        head = f"模型服务返回错误（{status}）"
    else:
        head = "连接模型服务失败"
    return LLMServiceError(f"{head}：{detail}")


def _looks_truncated(text: str) -> bool:
    """JSON 对象起了头但括号没闭合，判定为输出不完整。"""
    start = text.find("{")
    if start == -1:
        return False
    depth = 0
    in_string = False
    escaped = False
    for ch in text[start:]:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
        elif ch == '"':
            in_string = not in_string
        elif not in_string:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return False
    return depth > 0


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出中提取 JSON 对象，容忍代码围栏与前后说明文字。"""
    if not text or not text.strip():
        raise LLMError("模型返回为空")

    candidates: list[str] = []
    fenced = _FENCE_RE.search(text)
    if fenced:
        candidates.append(fenced.group(1))
    candidates.append(text.strip())

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    if _looks_truncated(text):
        raise LLMTruncatedError(
            f"模型输出在 JSON 写完前中断（已产出约 {len(text)} 字符，括号未闭合）。"
            "需要让模型精简表述后重试。"
        )

    preview = text[:300].replace("\n", " ")
    raise LLMError(f"模型输出无法解析为 JSON：{preview}")


MockPayload = Callable[[], dict[str, Any]]


class BaseProvider:
    name = "base"

    async def complete(self, system: str, user: str, *, mock: MockPayload | None = None) -> str:
        raise NotImplementedError

    async def stream(
        self, system: str, user: str, *, mock: MockPayload | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        """流式输出。产出 ("thinking", 片段) 或 ("text", 片段)。

        thinking 片段是思考模型的自然语言推理过程，仅供前端展示；
        text 片段是正文（JSON），参与结构解析。
        mock 是调用方给的离线占位输出，只有 mock 提供方会用到。
        """
        raise NotImplementedError
        yield ("text", "")  # pragma: no cover


class AnthropicCompatibleProvider(BaseProvider):
    """智谱 Anthropic 兼容端点。

    GLM-4.6 是思考模型，返回的 content 是块列表（thinking 块 + text 块），
    只取 text 块作为正文；thinking 块仅用于观察，不参与 JSON 解析。
    """

    name = "anthropic_compatible"

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        from anthropic import APIError, AsyncAnthropic

        self.model = model
        self._api_error = APIError
        self._client = AsyncAnthropic(
            base_url=base_url,
            api_key=api_key,
            timeout=settings.timeout,
        )

    def _kwargs(self, system: str, user: str) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "max_tokens": settings.max_tokens,
        }
        if not settings.thinking_enabled:
            kwargs["thinking"] = {"type": "disabled"}
            # anthropic SDK 2.6 起 messages.create/stream 不再接受顶层 temperature，
            # 只能经 extra_body 透传给上游；思考开启时上游也不接受自定义 temperature。
            kwargs["extra_body"] = {"temperature": settings.temperature}
        return kwargs

    async def complete(self, system: str, user: str, *, mock: MockPayload | None = None) -> str:
        try:
            message = await self._client.messages.create(**self._kwargs(system, user))
        except self._api_error as exc:
            raise _service_error(exc) from exc
        if message.stop_reason == "max_tokens":
            raise LLMTruncatedError(
                f"输出被 max_tokens({settings.max_tokens}) 截断，"
                f"已产出 {message.usage.output_tokens} token。请提高 LLM_MAX_TOKENS 或要求模型精简表述。"
            )
        return "".join(
            block.text for block in message.content if getattr(block, "type", "") == "text"
        )

    async def stream(
        self, system: str, user: str, *, mock: MockPayload | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        try:
            async with self._client.messages.stream(**self._kwargs(system, user)) as stream:
                async for event in stream:
                    if event.type != "content_block_delta":
                        continue
                    delta = event.delta
                    kind = getattr(delta, "type", "")
                    if kind == "thinking_delta":
                        yield ("thinking", delta.thinking)
                    elif kind == "text_delta":
                        # 正文增量才进 JSON 缓冲区
                        yield ("text", delta.text)
                final = await stream.get_final_message()
        except self._api_error as exc:
            raise _service_error(exc) from exc

        if final.stop_reason == "max_tokens":
            raise LLMTruncatedError(
                f"输出被 max_tokens({settings.max_tokens}) 截断，"
                f"已产出 {final.usage.output_tokens} token。请提高 LLM_MAX_TOKENS 或要求模型精简表述。"
            )


class MockProvider(BaseProvider):
    """离线占位实现，仅供前端联调使用。

    不调用任何模型：输出由调用方通过 mock 参数给出（各业务模块自己知道占位结果长什么样），
    内容带有明显的 [MOCK] 标记，便于区分真实模型输出。
    """

    name = "mock"

    async def complete(self, system: str, user: str, *, mock: MockPayload | None = None) -> str:
        if mock is None:
            raise LLMError("mock 模式下调用方没有提供占位输出")
        return json.dumps(mock(), ensure_ascii=False)

    async def stream(
        self, system: str, user: str, *, mock: MockPayload | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        yield ("thinking", "[MOCK] 正在根据档案做离线占位推理，以下输出为假数据，仅供前端联调。")
        payload = await self.complete(system, user, mock=mock)
        step = 160
        for index in range(0, len(payload), step):
            yield ("text", payload[index : index + step])


_provider: BaseProvider | None = None


def get_provider() -> BaseProvider:
    global _provider
    if _provider is not None:
        return _provider

    provider = settings.llm_provider
    if provider == "mock":
        _provider = MockProvider()
    elif provider == "anthropic_compatible":
        if not settings.anthropic_api_key:
            raise LLMError(
                "未配置 ANTHROPIC_COMPAT_API_KEY。请在 backend/.env 中填入智谱密钥。"
            )
        _provider = AnthropicCompatibleProvider(
            base_url=settings.anthropic_base_url,
            api_key=settings.anthropic_api_key,
            model=settings.anthropic_model,
        )
    else:
        raise LLMError(
            f"未知的 LLM_PROVIDER：{provider}。可选 anthropic_compatible / mock。"
        )
    return _provider
