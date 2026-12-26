import hashlib
import json
import os
import threading
import time

import openai

from equity_research import config

_clients = {}


def provider_limits() -> dict:
    # how many calls each provider may have open at once
    limits = {}
    for name, provider in config.PROVIDERS.items():
        limits[name] = threading.Semaphore(provider["max_concurrent"])
    return limits


_limits = provider_limits()
_log_lock = threading.Lock()
SERVER_BUSY_WAIT = 15
# replies are streamed, so this is the longest silence allowed between two pieces, not the length of a call
STALL_SECONDS = 60
MAX_REPLY_TOKENS = 16000


def get_client(provider: str) -> openai.OpenAI:
    if provider not in _clients:
        p = config.PROVIDERS[provider]
        _clients[provider] = openai.OpenAI(
            base_url=p["base_url"], api_key=os.environ[p["key_env"]], max_retries=0,
            timeout=STALL_SECONDS,
        )
    return _clients[provider]


def cache_key(provider, model, messages, tools, temperature, repeat_id, extra_body=None, must_call=None) -> str:
    data = [provider, model, messages, tools, temperature, repeat_id]
    if extra_body:
        data.append(extra_body)
    if must_call:
        data.append({"must_call": must_call})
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
    must_call: str | None = None,
) -> dict:
    if extra_body is None and model in config.MODEL_SETTINGS:
        extra_body = config.MODEL_SETTINGS[model]
    key = cache_key(provider, model, messages, tools, temperature, repeat_id, extra_body, must_call)
    cache_file = config.CACHE_DIR / "llm" / f"{key}.json"

    if cache_file.exists():
        saved = json.loads(cache_file.read_text(encoding="utf-8"))
        write_log(provider, model, run_id, agent, saved["usage"], 0.0, 0.0, cache_hit=True)
        return saved["message"]

    kwargs = {"model": model, "messages": messages, "temperature": temperature,
              "stream": True, "stream_options": {"include_usage": True}}
    if tools:
        kwargs["tools"] = tools
    if must_call:
        kwargs["tool_choice"] = {"type": "function", "function": {"name": must_call}}
    if extra_body:
        kwargs["extra_body"] = extra_body
    # a small model can repeat itself without end, and a stream that keeps sending is never stalled
    if not extra_body or "max_completion_tokens" not in extra_body:
        kwargs["max_tokens"] = MAX_REPLY_TOKENS

    start = time.time()
    with _limits[provider]:
        waited = time.time() - start
        limited = 0
        busy = 0
        while True:
            try:
                stream = get_client(provider).chat.completions.create(**kwargs)
                result, usage = read_stream(stream)
                break
            except openai.RateLimitError:
                limited += 1
                if limited == config.MAX_LIMIT_WAITS:
                    raise
                sleep_for = limit_wait(limited)
            except openai.APIError as error:
                busy += 1
                if not worth_retrying(error) or busy == config.MAX_RETRIES:
                    raise
                sleep_for = SERVER_BUSY_WAIT * busy
            time.sleep(sleep_for)
            waited += sleep_for

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"message": result, "usage": usage}), encoding="utf-8")

    write_log(provider, model, run_id, agent, usage, time.time() - start, waited, cache_hit=False)
    return result


def limit_wait(times: int) -> int:
    # a limit per minute is over soon; one that lasts longer is the day's limit, so ask less often
    if times <= 10:
        return 60
    return 15 * 60


def worth_retrying(error: openai.APIError) -> bool:
    if isinstance(error, (openai.APIConnectionError, openai.InternalServerError)):
        return True
    # an error sent in the middle of a stream has no status code; other coded errors (400, 401) are our request's fault
    return not isinstance(error, openai.APIStatusError)


def call_position(calls: dict, part) -> int:
    if part.index is not None:
        return part.index
    # Gemini sends no index: a new id starts a new call, a piece without an id continues the last one
    if part.id:
        for position, call in calls.items():
            if call["id"] == part.id:
                return position
        return len(calls)
    if calls:
        return max(calls)
    return 0


def read_stream(stream) -> tuple[dict, dict]:
    content = ""
    calls = {}
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    for chunk in stream:
        if chunk.usage:
            usage = {"prompt_tokens": chunk.usage.prompt_tokens, "completion_tokens": chunk.usage.completion_tokens}
        for choice in chunk.choices:
            delta = choice.delta
            if delta.content:
                content += delta.content
            # a tool call arrives in pieces: the id and name first, then the arguments a bit at a time
            pieces = delta.tool_calls
            if pieces is None:
                pieces = []
            for part in pieces:
                position = call_position(calls, part)
                if position not in calls:
                    calls[position] = {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                call = calls[position]
                if part.id:
                    call["id"] = part.id
                # Gemini sends a signature with each tool call and wants it back in the next request
                extra = part.model_extra
                if extra and extra.get("extra_content"):
                    call["extra_content"] = extra["extra_content"]
                if part.function and part.function.name:
                    call["function"]["name"] += part.function.name
                if part.function and part.function.arguments:
                    call["function"]["arguments"] += part.function.arguments
    tool_calls = None
    if calls:
        tool_calls = []
        for index in sorted(calls):
            tool_calls.append(calls[index])
    if content == "":
        content = None
    return {"content": content, "tool_calls": tool_calls}, usage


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
