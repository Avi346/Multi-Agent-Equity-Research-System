import hashlib
import json
import os
import threading
import time

import openai

from equity_research import config

_clients = {}
_limits = {name: threading.Semaphore(p["max_concurrent"]) for name, p in config.PROVIDERS.items()}
_log_lock = threading.Lock()
SERVER_BUSY_WAIT = 15


def get_client(provider: str) -> openai.OpenAI:
    if provider not in _clients:
        p = config.PROVIDERS[provider]
        _clients[provider] = openai.OpenAI(
            base_url=p["base_url"], api_key=os.environ[p["key_env"]], max_retries=0
        )
    return _clients[provider]


def cache_key(provider, model, messages, tools, temperature, repeat_id, extra_body=None) -> str:
    data = [provider, model, messages, tools, temperature, repeat_id]
    if extra_body:
        data.append(extra_body)
    text = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def call_llm(
    provider: str,
    model: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    temperature: float = 0.0,
    repeat_id: int = 0,
    run_id: str | None = None,
    agent: str | None = None,
    extra_body: dict | None = None,
) -> dict:
    key = cache_key(provider, model, messages, tools, temperature, repeat_id, extra_body)
    cache_file = config.CACHE_DIR / "llm" / f"{key}.json"

    if cache_file.exists():
        saved = json.loads(cache_file.read_text(encoding="utf-8"))
        write_log(provider, model, run_id, agent, saved["usage"], 0.0, 0.0, cache_hit=True)
        return saved["message"]

    kwargs = {"model": model, "messages": messages, "temperature": temperature}
    if tools:
        kwargs["tools"] = tools
    if extra_body:
        kwargs["extra_body"] = extra_body

    start = time.time()
    with _limits[provider]:
        waited = time.time() - start
        for attempt in range(config.MAX_RETRIES):
            try:
                response = get_client(provider).chat.completions.create(**kwargs)
                break
            except (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError) as error:
                if attempt == config.MAX_RETRIES - 1:
                    raise
                if isinstance(error, openai.RateLimitError):
                    sleep_for = 60
                elif isinstance(error, openai.InternalServerError):
                    sleep_for = SERVER_BUSY_WAIT * (attempt + 1)
                else:
                    sleep_for = 2**attempt
                time.sleep(sleep_for)
                waited += sleep_for

    message = response.choices[0].message
    result = {
        "content": message.content,
        "tool_calls": [tc.model_dump() for tc in message.tool_calls] if message.tool_calls else None,
    }
    usage = {
        "prompt_tokens": response.usage.prompt_tokens if response.usage else 0,
        "completion_tokens": response.usage.completion_tokens if response.usage else 0,
    }

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"message": result, "usage": usage}), encoding="utf-8")

    write_log(provider, model, run_id, agent, usage, time.time() - start, waited, cache_hit=False)
    return result


def write_log(provider, model, run_id, agent, usage, seconds, seconds_waiting, cache_hit):
    line = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "provider": provider,
        "model": model,
        "run_id": run_id,
        "agent": agent,
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "seconds": round(seconds, 2),
        "seconds_rate_limited": round(seconds_waiting, 2),
        "cache_hit": cache_hit,
    }
    with _log_lock, open(config.LLM_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
