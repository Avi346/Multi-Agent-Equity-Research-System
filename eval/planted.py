import csv
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from sqlmodel import select

from equity_research import config, db, tools, verifier
from equity_research.db import Claim, Document, Run
from eval import grade, run_eval

CHECKS_PATH = run_eval.RESULTS_DIR / "planted_checks.jsonl"
VERIFIER_PATH = run_eval.RESULTS_DIR / "planted_verifier.jsonl"
GROUPED_PATH = run_eval.RESULTS_DIR / "planted_verifier_grouped.jsonl"
# the same groups again, after the verifier was allowed to save more than one answer while wrapping up
FIXED_PATH = run_eval.RESULTS_DIR / "planted_verifier_fixed.jsonl"
# the final version of the code checks and of the verifier
FINAL_CHECKS_PATH = run_eval.RESULTS_DIR / "planted_checks_final.jsonl"
FINAL_PATH = run_eval.RESULTS_DIR / "planted_verifier_final.jsonl"
# real runs give the verifier 2-4 questions per company; all of a company's planted claims at once ran it dry
GROUP_SIZE = 4
GROUPS_AT_ONCE = 4
REVIEW_PATH = run_eval.RESULTS_DIR / "real_errors_review.csv"
REVIEW_COLUMNS = ["claim_id", "lane", "company", "period", "basis", "metric_label", "value", "unit", "xbrl_value",
                  "status", "page", "quote", "is_error"]
CODE_TYPES = ["wrong_page", "off_by_10_percent"]
VERIFIER_TYPES = ["wrong_year", "wrong_basis", "unit_scale", "wrong_column"]


def append_rows(path, rows: list[dict]) -> None:
    text = ""
    for row in rows:
        text += json.dumps(row) + "\n"
    with open(path, "a", encoding="utf-8") as file:
        file.write(text)


def planted_by_company() -> dict:
    companies = {}
    for row in grade.load_jsonl("planted_errors.jsonl"):
        if row["company"] not in companies:
            companies[row["company"]] = []
        companies[row["company"]].append(row)
    return companies


def new_run(company: str) -> int:
    with db.get_session() as session:
        run = Run(question=f"planted errors: {company}", companies=[company],
                  config={"verify": True, "experiment": "planted"}, status="done")
        session.add(run)
        session.commit()
        return run.id


def document_id(path: str) -> int | None:
    with db.get_session() as session:
        document = session.exec(select(Document).where(Document.path == path)).first()
        if document is None:
            return None
        return document.id


def check_planted(toolbox: dict, row: dict) -> tuple[str, str, Claim | None]:
    # the same checks write_claim runs, split so the layer that stopped a claim is known
    fields = {"value": row["value"], "value_low": None, "value_high": None, "label": None, "unit": row["unit"],
              "document_id": document_id(row["document"]), "page": row["page"], "quote": row["quote"]}
    if fields["document_id"] is None:
        return "citation", f"no document {row['document']}", None
    with db.get_session() as session:
        reason = tools.check_citation(session, toolbox, fields)
    if reason:
        return "citation", reason, None
    claim, reason = tools.checked_claim(toolbox, "numeric", row["statement"], row["metric_label"], row["period"],
                                        row["basis"], fields)
    if claim is None:
        return "write_claim", reason, None
    return "passed", "", claim


def check_company(company: str, rows: list[dict], save: bool) -> tuple[int, list[dict]]:
    run_id = new_run(company)
    toolbox = tools.make_tools(company, run_id, budget=0)
    results = []
    for row in rows:
        layer, reason, claim = check_planted(toolbox, row)
        claim_id = None
        if claim is not None and save:
            claim_id = tools.save_claim(claim)
        results.append({"id": row["id"], "error": row["error"], "company": company, "layer": layer,
                        "reason": reason, "run_id": run_id, "claim_id": claim_id})
    return run_id, results


def done_companies(path) -> list[str]:
    companies = []
    for row in run_eval.read_jsonl(path):
        if row["company"] not in companies:
            companies.append(row["company"])
    return companies


def run_checks(path) -> None:
    # code only, no model calls: which layer of write_claim stops each planted claim
    done = done_companies(path)
    for company, rows in planted_by_company().items():
        if company in done:
            continue
        _, results = check_company(company, rows, save=False)
        append_rows(path, results)
        print(f"{company}: {len(results)} planted claims checked")


def verifier_rows(company: str, results: list[dict]) -> list[dict] | None:
    # None when the verifier stopped early: claims it never answered would read as "unconfirmed"
    passed = []
    for result in results:
        if result["claim_id"] is not None:
            passed.append(result)
    if not passed:
        return []
    outcome = verifier.verify_company(company, passed[0]["run_id"])
    if outcome["error"]:
        print(f"{company}: verifier stopped: {outcome['error']}")
        return None
    rows = []
    with db.get_session() as session:
        for result in passed:
            claim = session.get(Claim, result["claim_id"])
            if claim.status == "pending":
                return None
            rows.append({"id": result["id"], "error": result["error"], "company": company, "status": claim.status,
                         "verifier_value": claim.verifier_value, "note": claim.verifier_note,
                         "run_id": result["run_id"]})
    return rows


def run_verifier_pass() -> int:
    # each try starts a new run, so a stopped verifier leaves nothing half-answered behind
    done = done_companies(VERIFIER_PATH)
    left = 0
    for company, rows in planted_by_company().items():
        if company in done:
            continue
        _, results = check_company(company, rows, save=True)
        found = verifier_rows(company, results)
        if found is None:
            # the verifier model is likely down; the other companies wait for the next pass
            left = len(planted_by_company()) - len(done_companies(VERIFIER_PATH))
            break
        if not found:
            # nothing reached the verifier; a marker row keeps the company from being tried again
            found = [{"id": None, "error": None, "company": company, "status": None}]
        append_rows(VERIFIER_PATH, found)
        print(f"{company}: {len(found)} claims verified")
    return left


def planted_groups(checks_path) -> list[tuple[str, str, list[dict]]]:
    # only claims that got past the code layers reach the verifier
    passed = []
    for row in run_eval.read_jsonl(checks_path):
        if row["layer"] == "passed":
            passed.append(row["id"])
    groups = []
    for company, rows in planted_by_company().items():
        waiting = []
        for row in rows:
            if row["id"] in passed:
                waiting.append(row)
        for start in range(0, len(waiting), GROUP_SIZE):
            groups.append((f"{company}-{start // GROUP_SIZE}", company, waiting[start:start + GROUP_SIZE]))
    return groups


def verify_group(group: tuple[str, str, list[dict]]) -> list[dict] | None:
    key, company, rows = group
    _, results = check_company(company, rows, save=True)
    found = verifier_rows(company, results)
    if found is None:
        return None
    if not found:
        found = [{"id": None, "error": None, "company": company, "status": None}]
    for row in found:
        row["group"] = key
    return found


def run_grouped_pass(path, checks_path) -> int:
    done = []
    for row in run_eval.read_jsonl(path):
        done.append(row["group"])
    waiting = []
    for group in planted_groups(checks_path):
        if group[0] not in done:
            waiting.append(group)
    left = 0
    with ThreadPoolExecutor(GROUPS_AT_ONCE) as pool:
        for group, found in zip(waiting, pool.map(verify_group, waiting)):
            if found is None:
                left += 1
                continue
            append_rows(path, found)
            print(f"{group[0]}: {len(found)} claims verified", flush=True)
    return left


def run_verifier(one_pass, cache_name: str = "planted") -> None:
    config.CACHE_DIR = config.ROOT_DIR / "cache" / "eval" / cache_name
    config.MAX_RETRIES = run_eval.PATIENT_RETRIES
    config.MAX_LIMIT_WAITS = run_eval.PATIENT_LIMIT_WAITS
    while True:
        left = one_pass()
        if left == 0:
            return
        print(f"{left} left; waiting {run_eval.WAIT_SECONDS // 60} minutes")
        time.sleep(run_eval.WAIT_SECONDS)


def empty_counts() -> dict:
    return {"total": 0, "citation": 0, "write_claim": 0, "verifier": 0, "passed": 0, "not_verified_yet": 0}


def planted_summary(check_rows: list[dict], verifier_found: list[dict]) -> dict:
    # per error type: how many each layer stopped; "passed" got through every layer that has run
    statuses = {}
    for row in verifier_found:
        if row["id"] is not None:
            statuses[row["id"]] = row["status"]
    summary = {}
    for row in check_rows:
        counts = summary.setdefault(row["error"], empty_counts())
        counts["total"] += 1
        if row["layer"] != "passed":
            counts[row["layer"]] += 1
        elif row["id"] not in statuses:
            counts["not_verified_yet"] += 1
        elif statuses[row["id"]] == "verified":
            counts["passed"] += 1
        else:
            counts["verifier"] += 1
    return summary


def rates(summary: dict) -> dict:
    # verifier off: only the code layers stop a claim, and they are final for every claim.
    # Verifier on: also the verifier, so a company still waiting on it is left out of the "on" rates
    caught_off = 0
    caught_on = 0
    total = 0
    graded = 0
    for error in VERIFIER_TYPES:
        counts = summary.get(error, empty_counts())
        total += counts["total"]
        graded += counts["total"] - counts["not_verified_yet"]
        caught_off += counts["citation"] + counts["write_claim"]
        caught_on += counts["citation"] + counts["write_claim"] + counts["verifier"]
    unchanged = summary.get("none", empty_counts())
    unchanged_graded = unchanged["total"] - unchanged["not_verified_yet"]
    rejected_on = unchanged["citation"] + unchanged["write_claim"] + unchanged["verifier"]
    rejected_off = unchanged["citation"] + unchanged["write_claim"]
    return {"total": total, "graded": graded, "catch_off": share(caught_off, total),
            "catch_on": share(caught_on, graded), "unchanged_total": unchanged["total"],
            "unchanged_graded": unchanged_graded, "wrongly_rejected_off": share(rejected_off, unchanged["total"]),
            "wrongly_rejected_on": share(rejected_on, unchanged_graded)}


def share(part: int, whole: int) -> float | None:
    if whole == 0:
        return None
    return part / whole


def code_layer_problems(summary: dict) -> list[str]:
    # write_claim must stop every wrong-page and off-by-10% claim by construction
    problems = []
    for error in CODE_TYPES:
        counts = summary.get(error, empty_counts())
        stopped = counts["citation"] + counts["write_claim"]
        if stopped != counts["total"]:
            problems.append(f"{error}: {counts['total'] - stopped} of {counts['total']} got past write_claim")
    return problems


REAL_LANES = ["ours_r0", "single_r0", "rag", "full"]
# real errors are checked against the filed XBRL figures; a claim counts only when its metric label is exactly
# the line's name once basis words are dropped, since "Exceptional item: profit on sale of assets" or
# "Adjusted profit after tax" are other figures
XBRL_NAMES = {
    "exceptional items": "exceptional_items",
    "exceptional item": "exceptional_items",
    "net profit": "net_profit",
    "profit for the period": "net_profit",
    "net profit for the period": "net_profit",
    "profit after tax": "net_profit",
    "revenue from operations": "revenue",
    "other income": "other_income",
}
BASIS_WORDS = ["consolidated", "standalone", "total", "for the quarter", "quarterly"]


def xbrl_item_of(metric_label: str) -> str | None:
    words = metric_label.lower().replace("_", " ")
    words = re.sub(r"\(.*?\)", " ", words)
    for word in BASIS_WORDS:
        words = re.sub(rf"\b{word}\b", " ", words)
    words = re.sub(r"[^a-z ]+", " ", words)
    words = re.sub(r"\s+", " ", words).strip()
    return XBRL_NAMES.get(words)


def xbrl_fact_for(claim: dict, facts: list[dict]) -> dict | None:
    item = xbrl_item_of(claim["metric_label"])
    if item is None or claim["basis"] is None:
        return None
    for fact in facts:
        if fact["item"] != item or fact["basis"] != claim["basis"]:
            continue
        if fact["company"] == claim["company"] and fact["period"] == claim["period"]:
            return fact
    return None


def real_claim_rows(run_id: int, facts: list[dict]) -> list[dict]:
    # signs are compared as absolute values: filings print a loss as (x) or as "Loss / (Gain)"
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id).order_by(Claim.id)).all()
        rows = []
        for claim in claims:
            if claim.kind != "numeric" or claim.value is None or claim.source != "pdf":
                continue
            record = grade.claim_dict(claim)
            record["basis"] = claim.basis
            fact = xbrl_fact_for(record, facts)
            if fact is None:
                continue
            right = grade.numbers_match(abs(claim.value), claim.unit, claim.precision, abs(fact["value"]),
                                        fact["unit"], True)
            rows.append({"run_id": run_id, "claim_id": claim.id, "replaces": claim.replaces, "item": fact["item"],
                         "status": claim.status, "right": right, "company": claim.company, "period": claim.period,
                         "basis": claim.basis, "metric_label": claim.metric_label, "value": claim.value,
                         "unit": claim.unit, "xbrl_value": fact["value"], "page": claim.page, "quote": claim.quote})
    return rows


def real_rows(lanes: list[str]) -> list[dict]:
    facts = grade.load_jsonl("xbrl_facts.jsonl")
    rows = []
    for lane in lanes:
        for job in grade.finished_jobs(lane).values():
            for row in real_claim_rows(job["run_id"], facts):
                row["lane"] = lane
                rows.append(row)
    return rows


def write_review(rows: list[dict]) -> None:
    # the mismatches go to the author, who marks is_error yes or no; rows already marked keep their mark
    marks = read_review_marks()
    text_rows = []
    for row in rows:
        if row["right"]:
            continue
        line = {}
        for column in REVIEW_COLUMNS:
            line[column] = row.get(column, "")
        line["is_error"] = marks.get(row["claim_id"], "")
        text_rows.append(line)
    with open(REVIEW_PATH, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(text_rows)


def read_review_marks() -> dict:
    marks = {}
    if not REVIEW_PATH.exists():
        return marks
    with open(REVIEW_PATH, newline="", encoding="utf-8") as file:
        for line in csv.DictReader(file):
            if line["is_error"].strip().lower() in ["yes", "no"]:
                marks[int(line["claim_id"])] = line["is_error"].strip().lower()
    return marks


def apply_review(rows: list[dict], marks: dict) -> list[dict]:
    # a mismatch the author marked "no" was a different printed figure, not an error; unmarked ones stay wrong.
    # Copies, so the review file is always written from the automatic result and no mark is lost
    reviewed = []
    for row in rows:
        copy = dict(row)
        if not row["right"] and marks.get(row["claim_id"]) == "no":
            copy["right"] = True
        reviewed.append(copy)
    return reviewed


def real_summary(rows: list[dict]) -> dict:
    # a wrong claim is caught when it did not end verified; a right one not verified was wrongly rejected.
    # A retry fixed an error when a wrong claim was replaced by a right one, and broke a claim the other way
    summary = {"wrong": 0, "wrong_caught": 0, "right": 0, "right_rejected": 0, "fixed": 0, "broke": 0,
               "retried_same": 0}
    by_id = {}
    for row in rows:
        by_id[row["claim_id"]] = row
    for row in rows:
        if row["right"]:
            summary["right"] += 1
            if row["status"] != "verified":
                summary["right_rejected"] += 1
        else:
            summary["wrong"] += 1
            if row["status"] != "verified":
                summary["wrong_caught"] += 1
        old = by_id.get(row["replaces"])
        if row["replaces"] is None or old is None:
            continue
        if not old["right"] and row["right"]:
            summary["fixed"] += 1
        elif old["right"] and not row["right"]:
            summary["broke"] += 1
        else:
            summary["retried_same"] += 1
    return summary


def main() -> None:
    db.create_db()
    run_eval.RESULTS_DIR.mkdir(exist_ok=True)
    command = sys.argv[1]
    if command == "checks":
        run_checks(CHECKS_PATH)
    if command == "verify":
        run_verifier(run_verifier_pass)
    if command == "verify-grouped":
        run_verifier(lambda: run_grouped_pass(GROUPED_PATH, CHECKS_PATH))
    if command == "verify-fixed":
        run_verifier(lambda: run_grouped_pass(FIXED_PATH, CHECKS_PATH), "planted_fixed")
    if command == "final":
        run_checks(FINAL_CHECKS_PATH)
        run_verifier(lambda: run_grouped_pass(FINAL_PATH, FINAL_CHECKS_PATH), "planted_final")
    if command == "summary":
        checks_path = CHECKS_PATH
        path = VERIFIER_PATH
        if len(sys.argv) > 2 and sys.argv[2] == "grouped":
            path = GROUPED_PATH
        if len(sys.argv) > 2 and sys.argv[2] == "fixed":
            path = FIXED_PATH
        if len(sys.argv) > 2 and sys.argv[2] == "final":
            checks_path = FINAL_CHECKS_PATH
            path = FINAL_PATH
        summary = planted_summary(run_eval.read_jsonl(checks_path), run_eval.read_jsonl(path))
        print(json.dumps(summary, indent=1))
        print(json.dumps(rates(summary), indent=1))
        for problem in code_layer_problems(summary):
            print("PROBLEM", problem)
    if command == "real":
        rows = real_rows(REAL_LANES)
        write_review(rows)
        print(json.dumps(real_summary(apply_review(rows, read_review_marks())), indent=1))
        print(f"mismatches to review: {REVIEW_PATH}")


if __name__ == "__main__":
    main()
