import json
import sys
import time
from pathlib import Path

import openai

from equity_research import config, db, graph, lead, report, router
from equity_research.db import Run
from eval import baselines

GOLD_DIR = Path(__file__).parent / "gold"
RESULTS_DIR = Path(__file__).parent / "results"
# free-tier limits refill on a rolling window, so a provider error means wait and try again, not give up
WAIT_SECONDS = 15 * 60
# after this many provider errors in one sitting a job is left for the next sitting of its lane
MAX_ATTEMPTS = 6
# llm.py waits 15 s more on each try, so 12 tries keep a call waiting out a busy provider for about
# 16 minutes, where the default 5 give up after 2.5 minutes and stop a job that may have run for 45
PATIENT_RETRIES = 12
PROVIDER_ERRORS = ["InternalServerError", "APITimeoutError", "APIConnectionError", "RateLimitError", "APIError"]
# one lane is one system and one repeat, run as its own process with its own cache folder,
# so a repeat never replays another repeat's cached replies
LANES = {
    "ours_r0": ("ours", "all"),
    "ours_r1": ("ours", "all"),
    "single_r0": ("single_agent", "all"),
    "single_r1": ("single_agent", "all"),
    "rag": ("rag", "main"),
    "full": ("full_context", "main"),
    "closed": ("closed_book", "main"),
    "freeform": ("ours", "freeform"),
    "router": ("router", "routing"),
}


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def load_jobs(lane: str) -> list[dict]:
    question_set = LANES[lane][1]
    if question_set == "freeform":
        rows = read_jsonl(GOLD_DIR / "freeform.jsonl")
    elif question_set == "routing":
        rows = read_jsonl(GOLD_DIR / "routing.jsonl")
    else:
        rows = read_jsonl(GOLD_DIR / "questions.jsonl")
    jobs = []
    for row in rows:
        if question_set == "main" and row["set"] != "main":
            continue
        question_type = row.get("type")
        if question_set == "freeform":
            question_type = None
        jobs.append({"id": row["id"], "question": row["question"], "companies": row.get("companies", []),
                     "periods": row.get("periods", []), "type": question_type,
                     "picked_companies": row.get("picked_companies", []),
                     "picked_periods": row.get("picked_periods", [])})
    return jobs


def ledger_path(lane: str) -> Path:
    return RESULTS_DIR / f"runs_{lane}.jsonl"


def job_state(events: list[dict], job_id: str) -> dict:
    # the ledger only grows; a job's state is its last event
    state = {"outcome": "new", "next": "new", "run_id": None, "events": 0}
    for event in events:
        if event["job"] == job_id:
            state = {"outcome": event["outcome"], "next": event["next"], "run_id": event["run_id"],
                     "events": state["events"] + 1}
    return state


def is_provider_error(text: str | None) -> bool:
    if not text:
        return False
    for name in PROVIDER_ERRORS:
        if text.startswith((name + ":", "Stopped: " + name + ":")):
            return True
    # two lanes write to one SQLite file; a write that waited too long is tried again like a busy provider
    return "database is locked" in text


def classify(system: str, run_id: int) -> tuple[str, str | None, str]:
    # returns the outcome, what to do next time, and the error
    with db.get_session() as session:
        run = session.get(Run, run_id)
        if run.status == "failed":
            if is_provider_error(run.report):
                # our system keeps a checkpoint and goes on from it; a baseline starts again
                if system == "ours":
                    return "provider_error", "resume", run.report
                return "provider_error", "new", run.report
            return "failed", None, run.report
        for entry in report.unresolved_errors(run):
            if is_provider_error(entry["error"]):
                return "provider_error", "new", f"{entry['company']} {entry['stage']}: {entry['error']}"
        if run.lead and is_provider_error(run.lead.get("error")):
            return "provider_error", "lead", run.lead["error"]
    return "done", None, ""


def start_new(system: str, job: dict) -> int:
    budget = baselines.CALLS_PER_COMPANY * len(job["companies"])
    if system == "ours":
        result = graph.run_research(job["question"], job["companies"], job["periods"], budget,
                                    question_type=job["type"])
    else:
        result = baselines.run_baseline(system, job["question"], job["companies"], job["periods"], budget,
                                        job["type"])
    return result["run_id"]


def resume(run_id: int) -> None:
    graph.resume_research(run_id)


def rerun_lead(run_id: int) -> None:
    # the claims are kept and verified already; only the lead, the report and the status are made again
    with db.get_session() as session:
        question_type = session.get(Run, run_id).config.get("question_type")
    lead.run_lead(run_id, question_type)
    report.make_report(run_id)
    graph.finish_run(run_id)


def attempt(system: str, job: dict, state: dict) -> dict:
    started = time.time()
    event = {"job": job["id"], "action": state["next"], "run_id": state["run_id"], "replaced": None,
             "outcome": "", "next": None, "error": "", "routing": None}
    try:
        if system == "router":
            event["routing"] = router.route(job["question"], job["picked_companies"], job["picked_periods"])
            event["outcome"] = "done"
        else:
            if state["next"] == "resume":
                resume(state["run_id"])
            elif state["next"] == "lead":
                rerun_lead(state["run_id"])
            else:
                # a fresh start leaves the earlier run in the database, named here as replaced
                event["replaced"] = state["run_id"]
                event["run_id"] = start_new(system, job)
            event["outcome"], event["next"], event["error"] = classify(system, event["run_id"])
    except openai.APIError as error:
        event["outcome"] = "provider_error"
        event["next"] = state["next"]
        event["error"] = f"{type(error).__name__}: {error}"
    # one bug must not stop a lane that runs for days; it is recorded as this job's failure
    except Exception as error:  # noqa: BLE001
        event["error"] = f"{type(error).__name__}: {error}"
        if is_provider_error(event["error"]):
            event["outcome"] = "provider_error"
            event["next"] = state["next"]
        else:
            # a bug, or a run our code refused: it counts as it is, and is never run again
            event["outcome"] = "failed"
    event["seconds"] = round(time.time() - started, 1)
    event["time"] = db.now_text()
    return event


def run_lane(lane: str) -> list[dict]:
    system = LANES[lane][0]
    config.CACHE_DIR = config.ROOT_DIR / "cache" / "eval" / lane
    config.MAX_RETRIES = PATIENT_RETRIES
    RESULTS_DIR.mkdir(exist_ok=True)
    db.create_db()
    jobs = load_jobs(lane)
    events = read_jsonl(ledger_path(lane))
    tries = {}
    next_try = {}
    while True:
        ran = False
        waiting = []
        for job in jobs:
            state = job_state(events, job["id"])
            if state["outcome"] in ["done", "failed"] or tries.get(job["id"], 0) >= MAX_ATTEMPTS:
                continue
            if next_try.get(job["id"], 0) > time.time():
                waiting.append(next_try[job["id"]])
                continue
            event = attempt(system, job, state)
            with ledger_path(lane).open("a", encoding="utf-8") as ledger:
                ledger.write(json.dumps(event, ensure_ascii=False) + "\n")
            events.append(event)
            print(f"{event['time']} {lane} {job['id']}: {event['outcome']} in {event['seconds']} s "
                  f"(run {event['run_id']}) {event['error'][:150]}", flush=True)
            if event["outcome"] == "provider_error":
                tries[job["id"]] = tries.get(job["id"], 0) + 1
                next_try[job["id"]] = time.time() + WAIT_SECONDS
            ran = True
            # back to the first unfinished job, so a job whose wait is over goes before later ones
            break
        if ran:
            continue
        if not waiting:
            return events
        time.sleep(max(1.0, min(waiting) - time.time()))


def lane_summary(lane: str) -> str:
    jobs = load_jobs(lane)
    events = read_jsonl(ledger_path(lane))
    counts = {"done": 0, "failed": 0, "provider_error": 0, "new": 0}
    seconds = 0.0
    for job in jobs:
        counts[job_state(events, job["id"])["outcome"]] += 1
    for event in events:
        seconds += event["seconds"]
    return (f"{lane}: {len(jobs)} jobs, {counts['done']} done, {counts['failed']} failed, "
            f"{counts['provider_error']} waiting to retry, {counts['new']} not started; {seconds / 3600:.1f} h so far")


def unfinished_jobs(lane: str) -> int:
    events = read_jsonl(ledger_path(lane))
    count = 0
    for job in load_jobs(lane):
        if job_state(events, job["id"])["outcome"] in ["new", "provider_error"]:
            count += 1
    return count


def run_chain(lanes: list[str]) -> None:
    # lanes one after another, pass after pass, until every job is done or failed for a reason that is
    # not the provider's; a busy provider is never a reason to stop, as its limits refill on a rolling window
    sitting = 0
    while True:
        sitting += 1
        for lane in lanes:
            try:
                run_lane(lane)
            # anything that stops a lane outside a job (a locked database at its start) waits and goes on
            except Exception as error:  # noqa: BLE001
                print(f"{db.now_text()} {lane} stopped: {type(error).__name__}: {error}", flush=True)
                time.sleep(WAIT_SECONDS)
            print(f"{db.now_text()} pass {sitting}: {lane_summary(lane)}", flush=True)
        left = 0
        for lane in lanes:
            left += unfinished_jobs(lane)
        if left == 0:
            return
        time.sleep(WAIT_SECONDS)


USAGE = "usage: python -m eval.run_eval status | run <lane> | chain <lane>,<lane>,..., lanes: " + ", ".join(LANES)


def main() -> None:
    if len(sys.argv) == 2 and sys.argv[1] == "status":
        for lane in LANES:
            print(lane_summary(lane))
        return
    if len(sys.argv) != 3 or sys.argv[1] not in ["run", "chain"]:
        print(USAGE)
        return
    lanes = sys.argv[2].split(",")
    for lane in lanes:
        if lane not in LANES:
            print(USAGE)
            return
    if sys.argv[1] == "chain":
        run_chain(lanes)
    else:
        run_lane(lanes[0])
        print(lane_summary(lanes[0]))


if __name__ == "__main__":
    main()
