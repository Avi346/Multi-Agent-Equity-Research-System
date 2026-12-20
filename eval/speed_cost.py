import json
import math
import statistics

from equity_research import config, db, report
from equity_research.db import Run
from eval import results, run_eval

SPEED_PATH = run_eval.RESULTS_DIR / "speed_cost.md"
# both ran across the night of 2026-12-16 while the laptop slept on battery (01:45 to 10:18)
SLEEP_JOBS = [("ours_r0", "A08"), ("single_r0", "A07")]
SPEED_LANES = {"ours": "ours_r0", "single": "single_r0", "rag": "rag", "full": "full", "closed": "closed"}


def first_try_jobs(lane: str) -> dict:
    # jobs finished in one sitting: their only ledger event is a finished new run, so the time is one clean run
    events = run_eval.read_jsonl(run_eval.ledger_path(lane))
    by_job = {}
    for event in events:
        if event["job"] not in by_job:
            by_job[event["job"]] = []
        by_job[event["job"]].append(event)
    chosen = {}
    for job_id, job_events in by_job.items():
        if len(job_events) != 1 or (lane, job_id) in SLEEP_JOBS:
            continue
        event = job_events[0]
        if event["action"] == "new" and event["outcome"] == "done" and event["run_id"] is not None:
            chosen[job_id] = event
    return chosen


def percentile_90(values: list[float]) -> float:
    # nearest rank: the smallest value with at least 90% of the values at or below it
    ordered = sorted(values)
    rank = math.ceil(0.9 * len(ordered))
    return ordered[rank - 1]


def stage_costs(lines: list[dict]) -> dict:
    costs = {}
    for line in lines:
        rupees = report.call_cost(line)
        if rupees is None:
            continue
        stage = report.stage_of(line["agent"])
        if stage not in costs:
            costs[stage] = 0.0
        costs[stage] += rupees
    return costs


def log_by_run() -> dict:
    # the call log is read once; report.log_lines reads it again for every run
    lines = {}
    if not config.LLM_LOG.exists():
        return lines
    with open(config.LLM_LOG, encoding="utf-8") as file:
        for text in file:
            line = json.loads(text)
            if line["run_id"] not in lines:
                lines[line["run_id"]] = []
            lines[line["run_id"]].append(line)
    return lines


def run_numbers(run: Run, log: dict, event: dict) -> dict:
    lines = []
    for line in log.get(str(run.id), []):
        if line["time"] >= run.created:
            lines.append(line)
    return {"seconds": event["seconds"], "rate_limited": run.seconds_rate_limited, "cost": run.cost_inr,
            "stages": dict(run.seconds_by_stage), "stage_costs": stage_costs(lines), "companies": len(run.companies)}


def collect_numbers(lanes: dict, log: dict) -> dict:
    numbers = {}
    for system, lane in lanes.items():
        numbers[system] = []
        for event in first_try_jobs(lane).values():
            with db.get_session() as session:
                run = session.get(Run, event["run_id"])
                numbers[system].append(run_numbers(run, log, event))
    return numbers


def speed_rows(numbers: dict) -> list[str]:
    lines = [("| System | Companies | Runs | Median minutes | 90th percentile minutes | Median minutes waiting "
             "on rate limits | Median cost (Rs) |"), "|---|---|---|---|---|---|---|"]
    for system, runs in numbers.items():
        for size in [1, 3, 5]:
            seconds = []
            waits = []
            costs = []
            for entry in runs:
                if entry["companies"] != size:
                    continue
                seconds.append(entry["seconds"])
                waits.append(entry["rate_limited"])
                costs.append(entry["cost"])
            if not seconds:
                continue
            lines.append(f"| {results.SYSTEM_NAMES[system]} | {size} | {len(seconds)} | "
                         f"{statistics.median(seconds) / 60:.1f} | {percentile_90(seconds) / 60:.1f} | "
                         f"{statistics.median(waits) / 60:.1f} | {statistics.median(costs):.2f} |")
    return lines


def stage_rows(numbers: dict) -> list[str]:
    # model time by stage, added up over calls; parallel companies make it more than clock time
    lines = ["| System | Stage | Model minutes (all runs) | Share of model time | Share of cost |", "|---|---|---|---|---|"]
    for system, runs in numbers.items():
        seconds = {}
        costs = {}
        for entry in runs:
            for stage, value in entry["stages"].items():
                seconds[stage] = seconds.get(stage, 0.0) + value
            for stage, value in entry["stage_costs"].items():
                costs[stage] = costs.get(stage, 0.0) + value
        total_seconds = sum_values(seconds)
        total_cost = sum_values(costs)
        for stage in sorted(seconds):
            cost_share = "no cost"
            if total_cost > 0:
                cost_share = f"{costs.get(stage, 0.0) / total_cost * 100:.0f}%"
            lines.append(f"| {results.SYSTEM_NAMES[system]} | {stage} | {seconds[stage] / 60:.1f} | "
                         f"{seconds[stage] / total_seconds * 100:.0f}% | {cost_share} |")
    return lines


def sum_values(values: dict) -> float:
    total = 0.0
    for value in values.values():
        total += value
    return total


def make_speed_cost(numbers: dict) -> str:
    left_out = []
    for lane, job_id in SLEEP_JOBS:
        left_out.append(f"{lane} {job_id}")
    lines = ["# Speed and cost", "",
             ("First-try jobs only (one sitting, no provider error), repeat 0. Left out because the laptop slept "
             f"during them: {', '.join(left_out)}. Cost is notional, at each model's published price. Waiting on rate "
             "limits is added up over calls, and companies run in parallel, so it can be more than the clock time."), ""]
    lines += speed_rows(numbers) + ["", "## Time and cost by stage", ""] + stage_rows(numbers)
    return "\n".join(lines) + "\n"


def main() -> None:
    db.create_db()
    numbers = collect_numbers(SPEED_LANES, log_by_run())
    SPEED_PATH.write_text(make_speed_cost(numbers), encoding="utf-8")
    print(f"written {SPEED_PATH}")


if __name__ == "__main__":
    main()
