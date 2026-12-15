import json

from equity_research import config, llm
from equity_research.router import route

# tests/test_router.py replays these replies, so the tests never call a live model; run again after changing
# prompts/router.md
QUESTIONS_FILE = config.ROOT_DIR / "tests" / "router_questions.json"


def record(case: dict) -> dict:
    replies = []
    real_call = llm.call_llm

    def recording_call(*args, **kwargs):
        message = real_call(*args, **kwargs)
        replies.append(message["content"])
        return message

    llm.call_llm = recording_call
    try:
        routed = route(case["question"], case["picked_companies"], case["picked_periods"])
    finally:
        llm.call_llm = real_call
    case["replies"] = replies
    return routed


def main() -> None:
    cases = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))
    for case in cases:
        routed = record(case)
        print(case["question"])
        print("  ", routed)
    QUESTIONS_FILE.write_text(json.dumps(cases, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
