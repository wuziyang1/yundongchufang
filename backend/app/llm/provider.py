"""LLM 接入层。

业务代码通过统一接口生成文本或请求工具。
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

    async def select_tools(self, system: str, user: str, definitions: list[dict]) -> list[tuple[str, Any]]:
        raise LLMError("当前模型未启用原生工具调用")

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
    supports_stream = True

    def __init__(self, base_url: str, api_key: str, model: str, *, thinking_enabled: bool | None = None) -> None:
        from anthropic import APIError, AsyncAnthropic

        self.model = model
        self._thinking = thinking_enabled
        self._api_error = APIError
        self._client = AsyncAnthropic(
            base_url=base_url,
            api_key=api_key,
            timeout=settings.timeout,
        )

    def _thinking_enabled(self) -> bool:
        return settings.thinking_enabled if self._thinking is None else self._thinking

    def _kwargs(self, system: str, user: str) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "max_tokens": settings.max_tokens,
        }
        if not self._thinking_enabled() and not self.model.lower().startswith("claude"):
            kwargs["thinking"] = {"type": "disabled"}
            # anthropic SDK 2.6 起 messages.create/stream 不再接受顶层 temperature，
            # 只能经 extra_body 透传给上游；思考开启或 Claude adaptive 模式下不传自定义 temperature。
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

    async def select_tools(self, system: str, user: str, definitions: list[dict]) -> list[tuple[str, Any]]:
        kwargs = self._kwargs(system, user)
        is_claude = self.model.lower().startswith("claude")
        thinking_on = is_claude or self._thinking_enabled()
        kwargs.update(max_tokens=2048 if thinking_on else 768, tools=definitions,
                      tool_choice={"type": "auto" if is_claude else "any"})
        if not thinking_on:
            kwargs["thinking"] = {"type": "disabled"}
        try:
            message = await self._client.messages.create(**kwargs)
        except self._api_error as exc:
            raise _service_error(exc) from exc
        if message.stop_reason == "max_tokens":
            raise ValueError("工具参数输出不完整")
        calls = [(block.name, block.input) for block in message.content if block.type == "tool_use"]
        if not calls:
            raise ValueError("模型未返回原生工具调用")
        return calls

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


class OpenAICompatibleProvider(BaseProvider):
    """OpenAI Chat Completions 兼容端点（/v1/chat/completions）。"""

    name = "openai_compatible"
    supports_stream = True

    def __init__(self, base_url: str, api_key: str, model: str, *, thinking_enabled: bool | None = None) -> None:
        from openai import APIError, AsyncOpenAI

        self.model = model
        self._thinking = thinking_enabled
        self._api_error = APIError
        normalized = base_url.strip().rstrip("/").removesuffix("/chat/completions")
        if not normalized.endswith("/v1"):
            normalized += "/v1"
        self._client = AsyncOpenAI(
            base_url=normalized,
            api_key=api_key,
            timeout=settings.timeout,
        )

    def _kwargs(self, system: str, user: str) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": settings.max_tokens,
            "temperature": settings.temperature,
        }
        thinking_on = settings.thinking_enabled if self._thinking is None else self._thinking
        if not thinking_on:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        return kwargs

    async def complete(self, system: str, user: str, *, mock: MockPayload | None = None) -> str:
        try:
            response = await self._client.chat.completions.create(**self._kwargs(system, user))
        except self._api_error as exc:
            raise _service_error(exc) from exc
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise LLMTruncatedError(
                f"输出被 max_tokens({settings.max_tokens}) 截断。"
                "请提高 LLM_MAX_TOKENS 或要求模型精简表述。"
            )
        return choice.message.content or ""

    async def select_tools(self, system: str, user: str, definitions: list[dict]) -> list[tuple[str, Any]]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["input_schema"],
                },
            }
            for item in definitions
        ]
        kwargs = self._kwargs(system, user)
        kwargs.update(max_tokens=768, temperature=0, tools=tools, tool_choice="required")
        try:
            response = await self._client.chat.completions.create(**kwargs)
        except self._api_error as exc:
            raise _service_error(exc) from exc
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise ValueError("工具参数输出不完整")
        tool_calls = choice.message.tool_calls or []
        if not tool_calls:
            raise ValueError("模型未返回原生工具调用")
        calls: list[tuple[str, Any]] = []
        for call in tool_calls:
            raw_args = call.function.arguments or "{}"
            try:
                parsed = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                raise ValueError(f"工具参数 JSON 解析失败：{exc}") from exc
            calls.append((call.function.name, parsed))
        return calls

    async def stream(
        self, system: str, user: str, *, mock: MockPayload | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        kwargs = self._kwargs(system, user)
        kwargs["stream"] = True
        finish_reason = None
        try:
            stream = await self._client.chat.completions.create(**kwargs)
            async for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
                delta = choice.delta
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    yield ("thinking", reasoning)
                if delta.content:
                    yield ("text", delta.content)
        except self._api_error as exc:
            raise _service_error(exc) from exc

        if finish_reason == "length":
            raise LLMTruncatedError(
                f"输出被 max_tokens({settings.max_tokens}) 截断。"
                "请提高 LLM_MAX_TOKENS 或要求模型精简表述。"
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
_router_provider: BaseProvider | None = None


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
    elif provider == "openai_compatible":
        if not settings.openai_api_key:
            raise LLMError(
                "未配置 OPENAI_COMPAT_API_KEY（或 ANTHROPIC_COMPAT_API_KEY）。请在 backend/.env 中填入密钥。"
            )
        _provider = OpenAICompatibleProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model=settings.openai_model,
        )
    else:
        raise LLMError(
            f"未知的 LLM_PROVIDER：{provider}。可选 anthropic_compatible / openai_compatible / mock。"
        )
    return _provider


def get_router_provider() -> BaseProvider:
    """返回问答路由专用的快模型；未配置或与主模型相同时复用主模型。"""
    global _router_provider
    if not settings.qa_router_model or settings.llm_provider == "mock" or settings.qa_router_model == settings.active_model:
        return get_provider()
    if _router_provider is not None and getattr(_router_provider, "model", "") == settings.qa_router_model:
        return _router_provider
    if settings.llm_provider == "anthropic_compatible":
        if not settings.anthropic_api_key:
            return get_provider()
        _router_provider = AnthropicCompatibleProvider(
            base_url=settings.anthropic_base_url,
            api_key=settings.anthropic_api_key,
            model=settings.qa_router_model,
            thinking_enabled=False,
        )
        return _router_provider
    if settings.llm_provider == "openai_compatible":
        if not settings.openai_api_key:
            return get_provider()
        _router_provider = OpenAICompatibleProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model=settings.qa_router_model,
            thinking_enabled=False,
        )
        return _router_provider
    return get_provider()
