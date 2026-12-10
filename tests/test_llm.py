import openai
import pytest

from equity_research import config, llm


class FakeRateLimit(openai.RateLimitError):
    def __init__(self):
        pass


class FakeServerBusy(openai.InternalServerError):
    def __init__(self):
        pass


class FakeCompletions:
    def __init__(self, fail_times=0):
        self.calls = 0
        self.fail_times = fail_times
        self.error = FakeRateLimit

    def create(self, **kwargs):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.error()
        return openai.types.chat.ChatCompletion(
            id="x",
            object="chat.completion",
            created=0,
            model=kwargs["model"],
            choices=[
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "hello"},
                }
            ],
            usage={"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
        )


class FakeClient:
    def __init__(self, completions):
        self.chat = type("Chat", (), {"completions": completions})()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "LLM_LOG", tmp_path / "llm_calls.jsonl")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    completions = FakeCompletions()
    monkeypatch.setattr(llm, "get_client", lambda provider: FakeClient(completions))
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


def test_retries_after_rate_limit(fake):
    fake.fail_times = 2
    result = llm.call_llm("groq", "m", MESSAGES)
    assert result["content"] == "hello"
    assert fake.calls == 3
    assert '"seconds_rate_limited": 120' in config.LLM_LOG.read_text()


def test_waits_longer_each_time_the_server_is_busy(fake):
    fake.fail_times = 2
    fake.error = FakeServerBusy
    llm.call_llm("groq", "m", MESSAGES)
    assert '"seconds_rate_limited": 45' in config.LLM_LOG.read_text()
