import httpx
import openai
import pytest
from openai.types.chat import ChatCompletionChunk

from equity_research import config, llm

REQUEST = httpx.Request("POST", "https://example.com")


def chunk(content=None, tool_calls=None, usage=None):
    choices = []
    if content is not None or tool_calls is not None:
        delta = {"role": "assistant", "content": content, "tool_calls": tool_calls}
        choices.append({"index": 0, "delta": delta, "finish_reason": None})
    return ChatCompletionChunk.model_validate({"id": "x", "object": "chat.completion.chunk", "created": 0,
                                               "model": "m", "choices": choices, "usage": usage})


USAGE = {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}
HELLO = [chunk("hel"), chunk("lo"), chunk(usage=USAGE)]


def rate_limit():
    return openai.RateLimitError("slow down", response=httpx.Response(429, request=REQUEST), body=None)


def server_busy():
    return openai.InternalServerError("busy", response=httpx.Response(503, request=REQUEST), body=None)


def connection_lost():
    return openai.APIConnectionError(request=REQUEST)


def bad_request():
    return openai.BadRequestError("bad", response=httpx.Response(400, request=REQUEST), body=None)


class FakeCompletions:
    def __init__(self):
        self.calls = 0
        self.attempts = []

    def create(self, **kwargs):
        self.calls += 1
        attempt = HELLO
        if self.attempts:
            attempt = self.attempts.pop(0)
        if isinstance(attempt, Exception):
            raise attempt
        return iter_chunks(attempt)


def iter_chunks(items):
    # an exception in the list is raised part way through the stream, as a stalled or broken stream would
    for item in items:
        if isinstance(item, Exception):
            raise item
        yield item


class FakeClient:
    def __init__(self, completions):
        self.chat = type("Chat", (), {"completions": completions})()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "LLM_LOG", tmp_path / "llm_calls.jsonl")
    completions = FakeCompletions()

    def no_sleep(seconds):
        pass

    def fake_client(provider):
        return FakeClient(completions)
    monkeypatch.setattr(llm.time, "sleep", no_sleep)
    monkeypatch.setattr(llm, "get_client", fake_client)
    return completions


MESSAGES = [{"role": "user", "content": "hi"}]


def test_second_call_uses_cache(fake):
    first = llm.call_llm("groq", "m", MESSAGES)
    second = llm.call_llm("groq", "m", MESSAGES)
    assert first == second == {"content": "hello", "tool_calls": None}
    assert fake.calls == 1


def test_repeat_id_skips_cache(fake):
    llm.call_llm("groq", "m", MESSAGES)
    llm.call_llm("groq", "m", MESSAGES, repeat_id=1)
    assert fake.calls == 2


def test_tool_calls_are_put_together_from_pieces(fake):
    fake.attempts = [[
        chunk(tool_calls=[{"index": 0, "id": "a", "type": "function",
                           "function": {"name": "read_page", "arguments": ""}}]),
        chunk(tool_calls=[{"index": 0, "function": {"arguments": '{"document_id": '}}]),
        chunk(tool_calls=[{"index": 0, "function": {"arguments": '1, "page": 9}'}}]),
        chunk(tool_calls=[{"index": 1, "id": "b", "type": "function",
                           "function": {"name": "list_documents", "arguments": "{}"}}]),
        chunk(usage=USAGE),
    ]]
    result = llm.call_llm("nvidia", "m", MESSAGES)
    assert result == {"content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "read_page", "arguments": '{"document_id": 1, "page": 9}'}},
        {"id": "b", "type": "function", "function": {"name": "list_documents", "arguments": "{}"}},
    ]}


def test_a_stream_without_usage_logs_zero_tokens(fake):
    fake.attempts = [[chunk("hello")]]
    assert llm.call_llm("groq", "m", MESSAGES)["content"] == "hello"
    assert '"prompt_tokens": 0' in config.LLM_LOG.read_text()


def test_retries_after_rate_limit(fake):
    fake.attempts = [rate_limit(), rate_limit()]
    result = llm.call_llm("groq", "m", MESSAGES)
    assert result["content"] == "hello"
    assert fake.calls == 3
    assert '"seconds_rate_limited": 120' in config.LLM_LOG.read_text()


def test_waits_longer_each_time_the_server_is_busy(fake):
    fake.attempts = [server_busy(), server_busy()]
    llm.call_llm("groq", "m", MESSAGES)
    assert '"seconds_rate_limited": 45' in config.LLM_LOG.read_text()


def test_waits_as_long_after_a_lost_connection(fake):
    fake.attempts = [connection_lost(), connection_lost()]
    llm.call_llm("groq", "m", MESSAGES)
    assert '"seconds_rate_limited": 45' in config.LLM_LOG.read_text()


def test_a_stream_that_stalls_halfway_is_retried_from_the_start(fake):
    fake.attempts = [[chunk("hel"), openai.APITimeoutError(request=REQUEST)], HELLO]
    assert llm.call_llm("nvidia", "m", MESSAGES)["content"] == "hello"
    assert fake.calls == 2


def test_an_error_sent_inside_the_stream_is_retried(fake):
    fake.attempts = [[chunk("hel"), openai.APIError("overloaded", request=REQUEST, body=None)], HELLO]
    assert llm.call_llm("nvidia", "m", MESSAGES)["content"] == "hello"
    assert fake.calls == 2


def test_a_bad_request_is_not_retried(fake):
    fake.attempts = [bad_request()]
    with pytest.raises(openai.BadRequestError):
        llm.call_llm("nvidia", "m", MESSAGES)
    assert fake.calls == 1


def test_gives_up_after_the_last_retry(fake):
    fake.attempts = [connection_lost()] * config.MAX_RETRIES
    with pytest.raises(openai.APIConnectionError):
        llm.call_llm("nvidia", "m", MESSAGES)
    assert fake.calls == config.MAX_RETRIES


def test_the_real_client_is_built_with_the_stall_limit(monkeypatch):
    # builds the actual openai client (no request is sent), so a setting it rejects fails here
    monkeypatch.setenv(config.PROVIDERS["groq"]["key_env"], "test-key")
    monkeypatch.setattr(llm, "_clients", {})
    client = llm.get_client("groq")
    assert client.timeout == llm.STALL_SECONDS and client.max_retries == 0
