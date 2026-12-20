from sqlmodel import select

from equity_research import db
from equity_research.db import Claim
from eval import grade, results, run_eval

ERRORS_PATH = run_eval.RESULTS_DIR / "errors.md"
ERROR_LANES = {"ours": "ours_r0", "single": "single_r0", "rag": "rag", "full": "full"}
CAUSES = ["missed", "said not disclosed", "right value, not accepted", "wrong period", "unit or scale",
          "total instead of items", "wrong company", "different value", "number where none is disclosed",
          "one-off where there is none", "no answer for the company"]


def all_claims(run_id: int) -> list[dict]:
    # every claim of the run, whatever the verifier said, to see which check stopped what
    with db.get_session() as session:
        rows = []
        for claim in session.exec(select(Claim).where(Claim.run_id == run_id).order_by(Claim.id)).all():
            record = grade.claim_dict(claim)
            record["source"] = claim.source
            rows.append(record)
        return rows


def on_item(claim: dict, label: dict) -> bool:
    # one-offs are named for what they were, so any amount in crore counts as one; other items need their words
    if claim["kind"] != "numeric" or claim["value"] is None:
        return False
    if label["item"] == "one_off":
        return claim["unit"] == "crore"
    return grade.item_of(claim["metric_label"]) == label["item"]


def scaled_match(claim: dict, label: dict) -> bool:
    for power in [-7, -6, -5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 6, 7]:
        moved = dict(claim)
        moved["value"] = claim["value"] * 10**power
        moved["precision"] = None
        if grade.claim_matches(moved, label):
            return True
    return False


def items_totals(label: dict, labels: list[dict]) -> list[float]:
    # the line's total is the signed sum (a 43.23 loss and a 29.98 gain net to 13.25); some filings add sizes
    signed = 0.0
    sizes = 0.0
    for other in labels:
        if other["item"] == "one_off" and grade.same_slot(other, label) and other["value"] is not None:
            signed += other["value"]
            sizes += abs(other["value"])
    return [abs(signed), sizes]


def is_total(value: float, totals: list[float]) -> bool:
    for total in totals:
        if total > 0 and abs(abs(value) - total) <= max(0.05, 0.005 * total):
            return True
    return False


def other_company_match(claim: dict, label: dict, labels: list[dict], companies: list[str]) -> bool:
    for other in labels:
        if other["company"] == label["company"] or other["company"] not in companies:
            continue
        if other["item"] != label["item"] or other["period"] != label["period"] or grade.label_kind(other) != "number":
            continue
        moved = dict(other)
        moved["company"] = claim["company"]
        if grade.claim_matches(claim, moved):
            return True
    return False


def number_cause(label: dict, labels: list[dict], usable: list[dict], everything: list[dict],
                 companies: list[str]) -> tuple[str, str]:
    for claim in everything:
        if claim["status"] not in ["verified", "pending"] and grade.claim_matches(claim, label):
            return "right value, not accepted", claim["status"]
    for claim in usable:
        if claim["company"] == label["company"] and claim["period"] != label["period"] and on_item(claim, label):
            moved = dict(label)
            moved["period"] = claim["period"]
            if grade.claim_matches(claim, moved):
                return "wrong period", claim["status"]
    found = []
    for claim in usable:
        if grade.same_slot(claim, label) and on_item(claim, label):
            found.append(claim)
    if not found:
        for claim in usable:
            refusal = claim["kind"] == "not_disclosed" and grade.same_slot(claim, label)
            if refusal and grade.item_of(claim["metric_label"]) == label["item"]:
                return "said not disclosed", claim["status"]
        return "missed", ""
    for claim in found:
        if scaled_match(claim, label):
            return "unit or scale", claim["status"]
    for claim in found:
        if label["item"] == "one_off" and is_total(claim["value"], items_totals(label, labels)):
            return "total instead of items", claim["status"]
    for claim in found:
        if other_company_match(claim, label, labels, companies):
            return "wrong company", claim["status"]
    return "different value", found[0]["status"]


def label_cause(label: dict, labels: list[dict], record: dict, everything: list[dict],
                companies: list[str]) -> tuple[str, str]:
    kind = grade.label_kind(label)
    if not record["claims"] and not record["lead"]:
        return "no answer for the company", ""
    if kind == "number":
        return number_cause(label, labels, record["claims"], everything, companies)
    if grade.result_for(record["lead"], label["company"]) is None:
        return "no answer for the company", ""
    if kind == "none":
        return "one-off where there is none", ""
    if grade.lead_uses_number(record["lead"], label):
        return "number where none is disclosed", ""
    return "missed", ""


def failures_for(system: str, lane: str, questions: dict, expected: dict, labels: list[dict], load=grade.load_run,
                 claims_of=all_claims) -> list[dict]:
    rows = []
    for question_id, job in grade.finished_jobs(lane).items():
        question = questions[question_id]
        record = results.job_record(job, load)
        everything = []
        if job["run_id"] is not None:
            everything = claims_of(job["run_id"])
        disputed = tuple(record["disputed"])
        for company in grade.answerable_companies(expected[question_id]):
            for label in grade.question_labels(question, labels, company):
                outcome = grade.grade_label(label, record["claims"], record["lead"], disputed)
                if outcome is None or outcome:
                    continue
                cause, status = label_cause(label, labels, record, everything, question["companies"])
                rows.append({"system": system, "question": question_id, "label": label["id"], "company": company,
                             "period": label["period"], "item": label["item"], "gold": label["value"],
                             "cause": cause, "verifier": status})
    return rows


def make_errors(rows: list[dict]) -> str:
    counts = {}
    for row in rows:
        key = (row["cause"], row["system"])
        counts[key] = counts.get(key, 0) + 1
    systems = list(ERROR_LANES)
    names = []
    for system in systems:
        names.append(results.SYSTEM_NAMES[system])
    lines = ["# Error breakdown", "",
             ("Every PDF-only label graded wrong, repeat 0, sorted by cause by code that compares the run's claims "
             "with the gold. \"Verifier\" is the final status of the claim behind the failure (blank: no claim)."), "",
             "| Cause | " + " | ".join(names) + " |", "|---|" + "---|" * len(systems)]
    for cause in CAUSES:
        cells = []
        for system in systems:
            cells.append(str(counts.get((cause, system), 0)))
        lines.append(f"| {cause} | " + " | ".join(cells) + " |")
    lines += ["", "## Known problems outside the labels", "",
              ("- single agent S2-5 crashed in report.py (`Format specifier missing precision`, a negative precision); "
              "fixed post-hoc on branch posthoc-fixes"),
              "- repeat 1 and 9 of 10 free-form questions were not run: NVIDIA stopped answering Kimi on 2026-12-19",
              "", "## All failures", "", "| System | Question | Label | Company | Period | Item | Gold | Cause | Verifier |",
              "|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(f"| {results.SYSTEM_NAMES[row['system']]} | {row['question']} | {row['label']} | {row['company']} "
                     f"| {row['period']} | {row['item']} | {row['gold']} | {row['cause']} | {row['verifier']} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    questions = results.by_id(grade.load_jsonl("questions.jsonl"))
    expected = results.by_id(grade.load_jsonl("expected.jsonl"))
    labels = grade.load_jsonl("pdf_facts.jsonl")
    rows = []
    for system, lane in ERROR_LANES.items():
        rows += failures_for(system, lane, questions, expected, labels)
    ERRORS_PATH.write_text(make_errors(rows), encoding="utf-8")
    print(f"written {ERRORS_PATH}: {len(rows)} failures")


if __name__ == "__main__":
    main()
