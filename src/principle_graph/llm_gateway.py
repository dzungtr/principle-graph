"""OpenAI-compatible chat-completions transport for the extraction seam."""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping


class GatewayError(RuntimeError):
    """An actionable error returned by, or encountered while calling, the gateway."""


_LOG = logging.getLogger(__name__)

# Compared case-insensitively against finish_reason and native_finish_reason;
# some providers report truncation only in the latter.
_TRUNCATED = {"length", "max_tokens", "max_output_tokens"}
_PROVIDER_ERRORS = {"error", "insufficient_system_resource"}
_REFUSALS = {"content_filter", "safety"}


class _BadReply(GatewayError):
    """A reply the gateway delivered but that cannot be used."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class ToolUseBlock:
    type: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class MessagesResponse:
    content: list[ToolUseBlock]


Transport = Callable[[str, Mapping[str, str], bytes, float], bytes]


class OpenAICompatibleMessagesClient:
    """Adapt OpenAI chat completions to the Anthropic-shaped MessagesClient protocol."""

    def __init__(self, base_url: str, *, model: str = "z-ai/glm-5.3-flash", api_key: str = "local-placeholder", timeout: float = 60, retries: int = 0, reasoning_effort: str = "", transport: Transport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key or "local-placeholder"
        self.timeout = timeout
        self.retries = retries
        self.reasoning_effort = reasoning_effort
        self._transport = transport or self._request

    def create(self, **kwargs: Any) -> MessagesResponse:
        payload: dict[str, Any] = {
            "model": kwargs.get("model", self.model),
            "messages": self._messages(kwargs.get("system"), kwargs.get("messages", [])),
            "max_tokens": kwargs.get("max_tokens", 4096),
        }
        if "tools" in kwargs:
            payload["tools"] = [self._tool(tool) for tool in kwargs["tools"]]
        if "tool_choice" in kwargs:
            payload["tool_choice"] = self._tool_choice(kwargs["tool_choice"])
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        choice = kwargs.get("tool_choice")
        forced = choice.get("name") if isinstance(choice, Mapping) and choice.get("type") == "tool" else None
        body = json.dumps(payload).encode()
        attempts = self.retries + 1
        for attempt in range(1, attempts + 1):
            try:
                return self._send(body, payload["max_tokens"], forced)
            except _BadReply as error:
                if not error.retryable:
                    raise
                if attempt == attempts:
                    raise GatewayError(f"{error} (after {attempts} attempts)") from None
                _LOG.warning("%s; retrying (attempt %d of %d)", error, attempt + 1, attempts)

    def _send(self, body: bytes, max_tokens: int, forced: str | None) -> MessagesResponse:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        try:
            raw = self._transport(self._endpoint(), headers, body, self.timeout)
            response = json.loads(raw)
        except GatewayError:
            raise
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as error:
            raise GatewayError(f"LLM gateway request failed: {getattr(error, 'reason', error)}") from None
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as error:
            raise _BadReply(f"LLM gateway returned malformed JSON: {error}") from None
        try:
            self._raise_on_error_body(response)
            choice = response["choices"][0]
            self._raise_on_error_body(choice)
            self._check_finish(response, choice, max_tokens)
            calls = choice["message"].get("tool_calls", [])
            if calls is None:
                calls = []
            if not isinstance(calls, list):
                raise TypeError("tool_calls is not an array")
            blocks = [self._tool_call(call) for call in calls]
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
            raise _BadReply(f"LLM gateway returned malformed response: {error}") from None
        if forced and all(block.name != forced for block in blocks):
            raise _BadReply(f"LLM reply did not return a {forced} tool call")
        return MessagesResponse(blocks)

    @staticmethod
    def _raise_on_error_body(part: Mapping[str, Any]) -> None:
        """Surface an ``error`` object carried inside a successful HTTP response."""
        error = part.get("error")
        if not error:
            return
        detail = error if isinstance(error, Mapping) else {"message": error}
        code = detail.get("code")
        # Client errors (bad key, quota, bad request) fail the same way every time.
        permanent = isinstance(code, int) and 400 <= code < 500 and code not in (408, 429)
        raise _BadReply(f"LLM gateway error {code}: {detail.get('message')}", retryable=not permanent)

    @staticmethod
    def _check_finish(response: Mapping[str, Any], choice: Mapping[str, Any], max_tokens: int) -> None:
        finish, native = choice.get("finish_reason"), choice.get("native_finish_reason")
        reasons = {str(reason).casefold() for reason in (finish, native) if reason}
        shown = f"finish_reason={finish}, native_finish_reason={native}"
        if reasons & _TRUNCATED:
            usage = response.get("usage") or {}
            reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            if reasoning is not None:
                shown += f", reasoning_tokens={reasoning} of {usage.get('completion_tokens')} completion tokens"
            # Reasoning length varies between attempts; an answer that alone
            # exceeds the limit does not.
            raise _BadReply(
                f"LLM reply truncated at max_tokens={max_tokens} ({shown}); raise the max-token "
                "setting or lower the reasoning effort or batch size",
                retryable=reasoning != 0)
        if reasons & _REFUSALS:
            raise _BadReply(f"LLM provider refused the reply ({shown})", retryable=False)
        if reasons & _PROVIDER_ERRORS:
            raise _BadReply(f"LLM provider reported an error ({shown})")

    def _endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        if self.base_url.endswith("/v1"):
            return self.base_url + "/chat/completions"
        return self.base_url + "/v1/chat/completions"

    @staticmethod
    def _messages(system: str | None, messages: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return ([{"role": "system", "content": system}] if system is not None else []) + [dict(message) for message in messages]

    @staticmethod
    def _tool(tool: Mapping[str, Any]) -> dict[str, Any]:
        return {"type": "function", "function": {"name": tool["name"], "description": tool.get("description", ""), "parameters": tool.get("input_schema", {})}}

    @staticmethod
    def _tool_choice(choice: Any) -> Any:
        if isinstance(choice, Mapping):
            if choice.get("type") == "auto":
                return "auto"
            if choice.get("type") == "any":
                return "required"
            # Anthropic's forced-tool shape maps to the OpenAI function shape;
            # the Anthropic dict passed through verbatim is not valid OpenAI.
            if choice.get("type") == "tool" and isinstance(choice.get("name"), str):
                return {"type": "function", "function": {"name": choice["name"]}}
        return choice

    @staticmethod
    def _tool_call(call: Mapping[str, Any]) -> ToolUseBlock:
        function = call["function"]
        arguments = function["arguments"]
        parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
        if not isinstance(parsed, dict):
            raise TypeError("tool-call arguments are not an object")
        return ToolUseBlock(type="tool_use", name=function["name"], input=parsed)

    def _request(self, url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> bytes:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as result:
                return result.read()
        except urllib.error.HTTPError as error:
            raise GatewayError(f"LLM gateway HTTP error {error.code}: {error.reason}") from None


OpenAIMessagesClient = OpenAICompatibleMessagesClient
