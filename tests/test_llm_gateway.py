import json
import pytest
from principle_graph.llm_gateway import GatewayError, OpenAICompatibleMessagesClient


def test_translates_request_and_tool_calls():
    seen = {}
    def transport(url, headers, body, timeout):
        seen.update(url=url, headers=headers, body=json.loads(body))
        return json.dumps({"choices": [{"message": {"content": "ignored", "tool_calls": [{"function": {"name": "propose_triple", "arguments": '{"subject":"rates"}'}}]}}]}).encode()
    client = OpenAICompatibleMessagesClient("http://gateway", model="m", transport=transport)
    response = client.create(model="m", system="rules", max_tokens=12, tool_choice={"type": "auto"}, tools=[{"name": "propose_triple", "description": "d", "input_schema": {"type": "object"}}], messages=[{"role": "user", "content": "text"}])
    assert seen["url"] == "http://gateway/v1/chat/completions"
    assert seen["body"] == {"model": "m", "messages": [{"role": "system", "content": "rules"}, {"role": "user", "content": "text"}], "max_tokens": 12, "tool_choice": "auto", "tools": [{"type": "function", "function": {"name": "propose_triple", "description": "d", "parameters": {"type": "object"}}}]}
    assert response.content[0].input == {"subject": "rates"}


def test_translates_forced_tool_choice_to_openai_shape():
    seen = {}
    def transport(url, headers, body, timeout):
        seen.update(body=json.loads(body))
        return json.dumps({"choices": [{"message": {"content": None, "tool_calls": [{"function": {"name": "scan_candidates", "arguments": "{}"}}]}}]}).encode()
    client = OpenAICompatibleMessagesClient("http://gateway", model="m", transport=transport)
    response = client.create(model="m", tool_choice={"type": "tool", "name": "scan_candidates"})
    assert seen["body"]["tool_choice"] == {"type": "function", "function": {"name": "scan_candidates"}}
    assert response.content[0].name == "scan_candidates"


def test_empty_tool_calls_and_bad_gateway_errors():
    client = OpenAICompatibleMessagesClient("http://gateway", transport=lambda *args: b'{"choices":[{"message":{"content":"ok"}}]}')
    assert client.create().content == []
    broken = OpenAICompatibleMessagesClient("http://gateway", transport=lambda *args: b"not-json")
    with pytest.raises(GatewayError, match="malformed JSON"):
        broken.create()


def _reply(arguments='{"a": 1}', *, name="t", finish="tool_calls", native=None, reasoning=None, calls=True):
    choice = {"finish_reason": finish, "message": {"content": None, "tool_calls": (
        [{"function": {"name": name, "arguments": arguments}}] if calls else [])}}
    if native is not None:
        choice["native_finish_reason"] = native
    body = {"choices": [choice]}
    if reasoning is not None:
        body["usage"] = {"completion_tokens": 100, "completion_tokens_details": {"reasoning_tokens": reasoning}}
    return json.dumps(body).encode()


def _scripted(*replies, retries=2, **kwargs):
    """A client over canned replies, plus the request bodies it sent."""
    queue, sent = list(replies), []

    def transport(url, headers, body, timeout):
        sent.append({"headers": headers, "body": json.loads(body), "timeout": timeout})
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return OpenAICompatibleMessagesClient("http://gateway", transport=transport, retries=retries, **kwargs), sent


_FORCED = {"type": "tool", "name": "t"}


@pytest.mark.parametrize("finish,native", [
    ("length", None), ("tool_calls", "length"), ("stop", "MAX_TOKENS"), ("tool_calls", "max_tokens")])
def test_truncation_is_an_explicit_error(finish, native):
    client, sent = _scripted(_reply(finish=finish, native=native), retries=0)
    with pytest.raises(GatewayError, match="truncated.*max_tokens=12"):
        client.create(max_tokens=12, tool_choice=_FORCED)


def test_truncation_with_cut_off_arguments_reports_truncation_not_bad_json():
    client, _ = _scripted(_reply('{"a": [', native="length"), retries=0)
    with pytest.raises(GatewayError, match="truncated"):
        client.create()


@pytest.mark.parametrize("bad", [
    _reply('{"a": '),
    _reply(calls=False, finish="stop"),
    _reply(name="other"),
    _reply(finish="error"),
    _reply(native="insufficient_system_resource"),
    _reply(native="length", reasoning=90),
    b"not-json",
    b'{"error": {"code": 502, "message": "upstream down"}}',
])
def test_bad_reply_is_retried_then_succeeds(bad):
    client, sent = _scripted(bad, _reply())
    assert client.create(tool_choice=_FORCED).content[0].input == {"a": 1}
    assert len(sent) == 2


def test_retries_are_bounded_and_the_error_counts_attempts():
    client, sent = _scripted(*[_reply(calls=False)] * 3)
    with pytest.raises(GatewayError, match="did not return a t tool call.*3 attempts"):
        client.create(tool_choice=_FORCED)
    assert len(sent) == 3


@pytest.mark.parametrize("bad,match", [
    (GatewayError("LLM gateway HTTP error 403: Forbidden"), "403"),
    (TimeoutError("timed out"), "timed out"),
    (b'{"error": {"code": 403, "message": "Key limit exceeded"}}', "Key limit exceeded"),
    (_reply(finish="content_filter"), "content_filter"),
    (_reply(native="length", reasoning=0), "truncated"),
])
def test_errors_a_retry_cannot_fix_are_raised_at_once(bad, match):
    client, sent = _scripted(bad, _reply())
    with pytest.raises(GatewayError, match=match):
        client.create(tool_choice=_FORCED)
    assert len(sent) == 1


def test_unforced_reply_without_tool_calls_is_accepted():
    client, sent = _scripted(_reply(calls=False, finish="stop"))
    assert client.create(tool_choice={"type": "auto"}).content == []


def test_reasoning_effort_api_key_and_timeout_reach_the_request():
    client, sent = _scripted(_reply(), reasoning_effort="low", api_key="k", timeout=7)
    client.create()
    assert sent[0]["body"]["reasoning_effort"] == "low"
    assert sent[0]["headers"]["Authorization"] == "Bearer k"
    assert sent[0]["timeout"] == 7


def test_reasoning_effort_is_omitted_when_unset():
    client, sent = _scripted(_reply())
    client.create()
    assert "reasoning_effort" not in sent[0]["body"]
