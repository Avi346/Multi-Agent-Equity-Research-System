import csv
import statistics

from equity_research import db
from equity_research.db import Run
from eval import grade, planted, run_eval

RESULTS_PATH = run_eval.RESULTS_DIR / "results.md"
FREEFORM_REVIEW_PATH = run_eval.RESULTS_DIR / "freeform_review.csv"
FREEFORM_COLUMNS = ["question", "fact", "value", "draft", "evidence", "present"]
# repeat 1 counts only for questions both ours and the single agent finished by then (PREREGISTRATION change log)
DEADLINE = "2026-12-21 23:59:59"
SYSTEMS = {
    "ours": ["ours_r0", "ours_r1"],
    "single": ["single_r0", "single_r1"],
    "rag": ["rag"],
    "full": ["full"],
    "closed": ["closed"],
}
SYSTEM_NAMES = {"ours": "Ours", "single": "Single agent", "rag": "Hybrid RAG", "full": "Full-context",
                "closed": "Closed-book"}
PAIRED_REPEAT = ["ours_r1", "single_r1"]


def by_id(rows: list[dict]) -> dict:
    found = {}
    for row in rows:
        found[row["id"]] = row
    return found


def repeat_one_questions(finished: dict) -> list[str]:
    # finished: lane -> finished_jobs(lane); a question counts when both lanes finished it by the deadline
    both = []
    first = finished[PAIRED_REPEAT[0]]
    second = finished[PAIRED_REPEAT[1]]
    for question_id, job in first.items():
        if question_id not in second:
            continue
        if job["time"] <= DEADLINE and second[question_id]["time"] <= DEADLINE:
            both.append(question_id)
    return sorted(both)


def wrong_company_claims(question: dict, labels: list[dict], claims: list[dict]) -> int:
    # a claim for one company whose figure matches another company's label for the same item and quarter in the
    # same question, and none of its own. Needs the item in the metric label, so one-offs named only by what they
    # were (a "labour code provision") are not checked
    count = 0
    for claim in claims:
        own_match = False
        other_match = False
        for label in labels:
            if label["source"] != "pdf_only" or label["type"] != question["type"]:
                continue
            if label["company"] not in question["companies"] or grade.label_kind(label) != "number":
                continue
            if label["period"] != claim["period"] or grade.item_of(claim["metric_label"]) != label["item"]:
                continue
            moved = dict(label)
            moved["company"] = claim["company"]
            if not grade.claim_matches(claim, moved):
                continue
            if label["company"] == claim["company"]:
                own_match = True
            else:
                other_match = True
        if other_match and not own_match:
            count += 1
    return count


def label_covered(label: dict, claims: list[dict], lead: dict) -> bool:
    kind = grade.label_kind(label)
    if kind == "not_disclosed":
        return grade.grade_label(label, claims, lead) is True
    for claim in claims:
        if not grade.same_slot(claim, label):
            continue
        if grade.claim_matches(claim, label):
            return True
        if grade.item_of(claim["metric_label"]) == label["item"]:
            return True
    return False


def coverage(question: dict, labels: list[dict], claims: list[dict], lead: dict) -> float | None:
    # share of the question's number and "not disclosed" labels the run answered, right or wrong
    total = 0
    covered = 0
    for company in question["companies"]:
        for label in grade.question_labels(question, labels, company):
            if grade.label_kind(label) == "none":
                continue
            total += 1
            if label_covered(label, claims, lead):
                covered += 1
    if total == 0:
        return None
    return covered / total


def number_share(question: dict, lead: dict) -> float:
    # closed-book: the share of companies it gave a number for instead of saying it does not know
    given = 0
    for company in question["companies"]:
        result = grade.result_for(lead, company)
        if result is not None and grade.gives_number(question["type"], result):
            given += 1
    return given / len(question["companies"])


def grade_job(question: dict, expected: dict, labels: list[dict], record: dict) -> dict:
    claims = record["claims"]
    lead = record["lead"]
    disputed = tuple(record["disputed"])
    facts = grade.fact_accuracy(question, expected, labels, claims, lead, disputed)
    answers = grade.answer_accuracy(question, expected, lead)
    return {"question": question["id"], "fact": grade.question_score(facts), "answer": grade.question_score(answers),
            "coverage": coverage(question, labels, claims, lead),
            "wrong_company": wrong_company_claims(question, labels, claims),
            "numbers_given": number_share(question, lead),
            "disputed": len(record["disputed"]), "usable": len(claims)}


def job_record(job: dict, load) -> dict:
    # a job that crashed before its run id was saved has nothing to grade: an empty answer, wrong on every count
    if job["run_id"] is None:
        return {"claims": [], "disputed": [], "lead": {}}
    return load(job["run_id"])


def collect(system: str, questions: dict, expected: dict, labels: list[dict], finished: dict,
            load=grade.load_run) -> dict:
    # graded jobs and the questions not run, for one system; repeat 1 only where the deadline rule allows
    allowed_repeat_one = repeat_one_questions(finished)
    graded = []
    not_run = []
    for repeat, lane in enumerate(SYSTEMS[system]):
        jobs = finished[lane]
        for job_info in run_eval.load_jobs(lane):
            question_id = job_info["id"]
            if repeat == 1 and question_id not in allowed_repeat_one:
                continue
            if question_id not in jobs:
                if repeat == 0:
                    not_run.append(question_id)
                continue
            row = grade_job(questions[question_id], expected[question_id], labels, job_record(jobs[question_id], load))
            row["repeat"] = repeat
            row["outcome"] = jobs[question_id]["outcome"]
            graded.append(row)
    return {"graded": graded, "not_run": not_run}


def scores(graded: list[dict], key: str, question_ids: list[str]) -> dict:
    # question id -> one value per repeat; a question with no graded company has no value
    found = {}
    for row in graded:
        if row["question"] not in question_ids or row[key] is None:
            continue
        if row["question"] not in found:
            found[row["question"]] = []
        found[row["question"]].append(float(row[key]))
    return found


def percent(summary: dict) -> str:
    if summary["mean"] is None:
        return "no data"
    return (f"{summary['mean'] * 100:.0f}% ({summary['low'] * 100:.0f} to {summary['high'] * 100:.0f}), "
            f"n={summary['questions']}")


def points(summary: dict) -> str:
    if summary["mean"] is None:
        return "no data"
    return (f"{summary['mean'] * 100:+.0f} points ({summary['low'] * 100:+.0f} to {summary['high'] * 100:+.0f}), "
            f"n={summary['questions']}")


def verdict(summary: dict) -> str:
    # the preregistered test: supported only when the whole 95% interval of ours minus single lies above 0
    if summary["mean"] is None:
        return "not tested: no question has both systems"
    if summary["low"] > 0:
        return "supported: the interval lies above 0"
    if summary["high"] < 0:
        return "not supported: the interval lies below 0 (the single agent did better)"
    return "not supported: the interval includes 0"


def count_text(summary: dict) -> str:
    if summary["mean"] is None:
        return "no data"
    return f"{summary['mean']:.2f} ({summary['low']:.2f} to {summary['high']:.2f}), n={summary['questions']}"


def question_ids(questions: dict, question_set: str, size: int | None = None, field: str = "",
                 value: str = "") -> list[str]:
    chosen = []
    for question in questions.values():
        if question["set"] != question_set:
            continue
        if size is not None and len(question["companies"]) != size:
            continue
        if field and question[field] != value:
            continue
        chosen.append(question["id"])
    return sorted(chosen)


def scaling_section(collected: dict, questions: dict) -> list[str]:
    lines = ["## 1. Isolation scaling (headline)", "",
             ("PDF-only fact accuracy, ours vs the single agent, on the S1 to S4 groups. "
             "95% intervals by cluster bootstrap over questions."), "",
             "| Companies | Ours | Single agent | Ours minus single |", "|---|---|---|---|"]
    for size in [1, 3, 5]:
        ids = question_ids(questions, "scaling", size)
        ours = scores(collected["ours"]["graded"], "fact", ids)
        single = scores(collected["single"]["graded"], "fact", ids)
        lines.append(f"| {size} | {percent(grade.cluster_bootstrap(ours))} | "
                     f"{percent(grade.cluster_bootstrap(single))} | {points(grade.paired_difference(ours, single))} |")
    five = question_ids(questions, "scaling", 5)
    difference = grade.paired_difference(scores(collected["ours"]["graded"], "fact", five),
                                         scores(collected["single"]["graded"], "fact", five))
    lines += ["", f"**Hypothesis (ours more accurate at 5 companies): {verdict(difference)}.**", "",
              "Secondary measures:", "",
              ("| Companies | Coverage, ours | Coverage, single | Wrong-company claims per run, ours | "
              "Wrong-company claims per run, single |"), "|---|---|---|---|---|"]
    for size in [1, 3, 5]:
        ids = question_ids(questions, "scaling", size)
        cells = []
        for key in ["coverage", "wrong_company"]:
            for system in ["ours", "single"]:
                summary = grade.cluster_bootstrap(scores(collected[system]["graded"], key, ids))
                if key == "coverage":
                    cells.append(percent(summary))
                else:
                    cells.append(count_text(summary))
        lines.append(f"| {size} | {cells[0]} | {cells[1]} | {cells[2]} | {cells[3]} |")
    return lines


def main_section(collected: dict, questions: dict) -> list[str]:
    ids = question_ids(questions, "main")
    lines = ["## 3. Main comparison", "", "The 16 main questions, one company each.", "",
             "| System | Answer accuracy | PDF-only fact accuracy | Coverage |", "|---|---|---|---|"]
    for system in SYSTEMS:
        graded = collected[system]["graded"]
        lines.append(f"| {SYSTEM_NAMES[system]} | {percent(grade.cluster_bootstrap(scores(graded, 'answer', ids)))} | "
                     f"{percent(grade.cluster_bootstrap(scores(graded, 'fact', ids)))} | "
                     f"{percent(grade.cluster_bootstrap(scores(graded, 'coverage', ids)))} |")
    groups = [("Type A", "type", "A"), ("Type B", "type", "B"), ("Normal", "difficulty", "normal"),
              ("Hard", "difficulty", "hard")]
    names = []
    for group in groups:
        names.append(group[0])
    lines += ["", "Answer accuracy by group:", "", "| System | " + " | ".join(names) + " |",
              "|---|" + "---|" * len(groups)]
    for system in SYSTEMS:
        cells = []
        for _, field, value in groups:
            group_ids = question_ids(questions, "main", field=field, value=value)
            cells.append(percent(grade.cluster_bootstrap(scores(collected[system]["graded"], "answer", group_ids))))
        lines.append(f"| {SYSTEM_NAMES[system]} | " + " | ".join(cells) + " |")
    closed = grade.cluster_bootstrap(scores(collected["closed"]["graded"], "numbers_given", ids))
    lines += ["", f"Closed-book gave a number instead of saying it does not know for {percent(closed)} of questions."]
    return lines


def disputed_section(collected: dict) -> list[str]:
    lines = ["## Disputed claims", "",
             "Claims the verifier still disagreed with after the retry; left out of accuracy.", "",
             "| System | Disputed | Usable | Disputed rate |", "|---|---|---|---|"]
    for system in SYSTEMS:
        disputed = 0
        usable = 0
        for row in collected[system]["graded"]:
            disputed += row["disputed"]
            usable += row["usable"]
        rate = "no claims"
        if disputed + usable > 0:
            rate = f"{disputed / (disputed + usable) * 100:.1f}%"
        lines.append(f"| {SYSTEM_NAMES[system]} | {disputed} | {usable} | {rate} |")
    return lines


def runs_section(collected: dict, finished: dict) -> list[str]:
    lines = ["## Runs graded", "", (f"Repeat 1 counts only where both ours and the single agent finished it by "
             f"{DEADLINE}: {len(repeat_one_questions(finished))} questions."), "",
             "| System | Jobs graded | Failed (graded as they are) | Not run |", "|---|---|---|---|"]
    for system in SYSTEMS:
        failed = 0
        for row in collected[system]["graded"]:
            if row["outcome"] == "failed":
                failed += 1
        not_run = ", ".join(collected[system]["not_run"])
        if not not_run:
            not_run = "none"
        lines.append(f"| {SYSTEM_NAMES[system]} | {len(collected[system]['graded'])} | {failed} | {not_run} |")
    return lines


def make_results(load=grade.load_run, more: bool = True) -> str:
    questions = by_id(grade.load_jsonl("questions.jsonl"))
    expected = by_id(grade.load_jsonl("expected.jsonl"))
    labels = grade.load_jsonl("pdf_facts.jsonl")
    finished = {}
    for lanes in SYSTEMS.values():
        for lane in lanes:
            finished[lane] = grade.finished_jobs(lane)
    collected = {}
    for system in SYSTEMS:
        collected[system] = collect(system, questions, expected, labels, finished, load)
    lines = ["# Results", ""]
    lines += runs_section(collected, finished) + [""]
    lines += scaling_section(collected, questions) + [""]
    lines += main_section(collected, questions) + [""]
    lines += disputed_section(collected) + [""]
    if not more:
        return "\n".join(lines)
    lines += verifier_section(run_eval.read_jsonl(planted.CHECKS_PATH), run_eval.read_jsonl(planted.VERIFIER_PATH),
                              planted.real_summary(planted.apply_review(planted.real_rows(planted.REAL_LANES),
                                                                        planted.read_review_marks()))) + [""]
    freeform_gold = grade.load_jsonl("freeform.jsonl")
    freeform_finished = grade.finished_jobs("freeform")
    rows = freeform_rows(freeform_gold, freeform_finished, load)
    write_freeform_review(rows)
    lines += freeform_section(freeform_gold, freeform_finished, rows, read_freeform_marks(), load) + [""]
    lines += router_section(grade.load_jsonl("routing.jsonl"), last_events("router")) + [""]
    lines += supervisor_section(questions, labels, finished["ours_r0"], load) + [""]
    return "\n".join(lines)


def main() -> None:
    text = make_results()
    RESULTS_PATH.write_text(text, encoding="utf-8")
    print(f"written {RESULTS_PATH}")



def last_events(lane: str) -> dict:
    found = {}
    for event in run_eval.read_jsonl(run_eval.ledger_path(lane)):
        found[event["job"]] = event
    return found


def route_matches(expected: dict, routing: dict | None) -> bool:
    # route, question type, companies and periods all match (in any order), and the router stops when the gold says
    if routing is None:
        return False
    stopped = len(routing.get("problems", [])) > 0
    return (routing.get("route") == expected["route"] and routing.get("question_type") == expected["question_type"]
            and sorted(routing.get("companies", [])) == sorted(expected["companies"])
            and sorted(routing.get("periods", [])) == sorted(expected["periods"])
            and stopped == expected["stopped"])


def router_section(gold: list[dict], events: dict) -> list[str]:
    right = 0
    ran = 0
    rows = []
    for item in gold:
        event = events.get(item["id"])
        routing = None
        if event is not None and event["outcome"] == "done":
            routing = event["routing"]
            ran += 1
        ok = route_matches(item["expected"], routing)
        if ok:
            right += 1
        status = "not run"
        if routing is not None:
            status = "right"
            if not ok:
                got = (f"{routing.get('route')}, {routing.get('question_type')}, {routing.get('companies')}, "
                       f"{routing.get('periods')}, problems {routing.get('problems')}")
                status = f"wrong (got {got})"
        rows.append(f"| {item['id']} | {status} |")
    summary = (f"Route, type, companies and periods all match, and it stops when it should: {right} of {len(gold)} "
               f"({ran} run). R09 must go out of scope; R10 must stop on Apollo, which is not in the data.")
    lines = ["## 4b. Router", "", summary, "", "| Question | Result |", "|---|---|"]
    return lines + rows


def share_text(part: int, whole: int) -> str:
    if whole == 0:
        return "no data"
    return f"{part} of {whole} ({part / whole * 100:.0f}%)"


def verifier_section(check_rows: list[dict], verifier_found: list[dict], real: dict) -> list[str]:
    summary = planted.planted_summary(check_rows, verifier_found)
    rates = planted.rates(summary)
    lines = ["## 2. Verifier on vs off", "", "Planted claims, by the layer that stopped them:", "",
             "| Error | Claims | Citation check | Value check | Verifier | Passed | Waiting for the verifier |",
             "|---|---|---|---|---|---|---|"]
    for error in planted.CODE_TYPES + planted.VERIFIER_TYPES + ["none"]:
        counts = summary.get(error, planted.empty_counts())
        lines.append(f"| {error} | {counts['total']} | {counts['citation']} | {counts['write_claim']} | "
                     f"{counts['verifier']} | {counts['passed']} | {counts['not_verified_yet']} |")
    problems = planted.code_layer_problems(summary)
    check = "all wrong-page and off-by-10% claims were stopped by write_claim, as designed"
    if problems:
        check = "NOT all stopped by write_claim: " + "; ".join(problems)
    lines += ["", f"Code check: {check}.", ""]
    catch_on = "waiting for the verifier"
    rejected_on = "waiting for the verifier"
    if rates["catch_on"] is not None:
        catch_on = f"{rates['catch_on'] * 100:.0f}% of {rates['graded']}"
    if rates["wrongly_rejected_on"] is not None:
        rejected_on = f"{rates['wrongly_rejected_on'] * 100:.0f}% of {rates['unchanged_graded']}"
    lines += ["| | Verifier off | Verifier on |", "|---|---|---|",
              (f"| Caught: wrong year, basis, unit scale, column | {rates['catch_off'] * 100:.0f}% of {rates['total']} "
              f"| {catch_on} |"),
              (f"| Wrongly rejected: unchanged claims | {rates['wrongly_rejected_off'] * 100:.0f}% of "
              f"{rates['unchanged_total']} | {rejected_on} |"), ""]
    lines += [("Real claims from the runs, checked against the filed XBRL figures (each mismatch reviewed by the "
              "author):"), "",
              f"- wrong claims: {real['wrong']}, caught by the verifier: {real['wrong_caught']}",
              f"- right claims the verifier did not accept: {share_text(real['right_rejected'], real['right'])}",
              (f"- retries: {real['fixed']} fixed an error, {real['broke']} broke a right claim, "
              f"{real['retried_same']} changed nothing")]
    return lines


def freeform_draft(fact: dict, record: dict) -> tuple[str, str]:
    # code drafts "yes" only for a fact with a number a usable claim matches; every other fact is left to the author
    if fact["value"] is None:
        return "", ""
    for claim in record["claims"]:
        if claim["kind"] != "numeric" or claim["value"] is None:
            continue
        if grade.numbers_match(abs(claim["value"]), claim["unit"], claim["precision"], abs(fact["value"]),
                               fact["unit"], False):
            return "yes", claim["metric_label"]
    return "", ""


def read_freeform_marks() -> dict:
    marks = {}
    if not FREEFORM_REVIEW_PATH.exists():
        return marks
    with open(FREEFORM_REVIEW_PATH, newline="", encoding="utf-8") as file:
        for line in csv.DictReader(file):
            mark = line["present"].strip().lower()
            if mark in ["yes", "no"]:
                marks[(line["question"], line["fact"])] = mark
    return marks


def freeform_rows(gold: list[dict], finished: dict, load) -> list[dict]:
    rows = []
    for question in gold:
        if question["id"] not in finished:
            continue
        record = job_record(finished[question["id"]], load)
        facts = list(question["key_facts"])
        if question["not_disclosed"]:
            facts.append({"text": "says the figure is not disclosed and gives no number", "value": None, "unit": ""})
        for fact in facts:
            draft, evidence = freeform_draft(fact, record)
            rows.append({"question": question["id"], "fact": fact["text"], "value": fact["value"], "draft": draft,
                         "evidence": evidence, "present": ""})
    return rows


def write_freeform_review(rows: list[dict]) -> None:
    marks = read_freeform_marks()
    with open(FREEFORM_REVIEW_PATH, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FREEFORM_COLUMNS)
        writer.writeheader()
        for row in rows:
            line = dict(row)
            line["present"] = marks.get((row["question"], row["fact"]), "")
            writer.writerow(line)


def freeform_section(gold: list[dict], finished: dict, rows: list[dict], marks: dict, load) -> list[str]:
    present = 0
    marked = 0
    waiting = 0
    for row in rows:
        mark = marks.get((row["question"], row["fact"]))
        if mark is None:
            waiting += 1
            continue
        marked += 1
        if mark == "yes":
            present += 1
    first_draft = 0
    removed = 0
    ran = []
    not_run = []
    for question in gold:
        if question["id"] not in finished:
            not_run.append(question["id"])
            continue
        ran.append(question["id"])
        lead = job_record(finished[question["id"]], load)["lead"]
        for problem in lead.get("first_draft_problems", []):
            if "is not in the findings" in problem:
                first_draft += 1
        removed += len(lead.get("removed_numbers", []))
    not_run_text = ", ".join(not_run)
    if not not_run_text:
        not_run_text = "none"
    return ["## 4a. Free-form", "", f"Run: {', '.join(ran)}; not run: {not_run_text}.", "",
            f"- key facts present (reviewed by hand): {share_text(present, marked)}; {waiting} facts waiting for review",
            (f"- unsupported numbers: {first_draft} in first drafts, {removed} left after the rewrite and removed by "
            "code, so none reach a report"),
            "- \"not disclosed\" accuracy (FF09, FF10): in the key facts above when they ran"]


def supervisor_counts(run: Run) -> dict:
    follow_ups = 0
    followed = 0
    for entry in run.rounds:
        if entry.get("decision") == "follow_up":
            follow_ups += 1
        followed += len(entry.get("leads_followed", []))
    return {"follow_ups": follow_ups, "leads": len(run.leads), "followed": followed}


def recovered_labels(question: dict, labels: list[dict], record: dict) -> int:
    # right labels whose only matching claim was written in a follow-up round
    first_round = []
    for claim in record["claims"]:
        if claim["round"] == 1:
            first_round.append(claim)
    count = 0
    for company in question["companies"]:
        for label in grade.question_labels(question, labels, company):
            if grade.label_kind(label) != "number":
                continue
            right_now = grade.grade_label(label, record["claims"], record["lead"])
            right_after_round_one = grade.grade_label(label, first_round, record["lead"])
            if right_now and not right_after_round_one:
                count += 1
    return count


def supervisor_section(questions: dict, labels: list[dict], finished: dict, load) -> list[str]:
    by_size = {1: [], 3: [], 5: []}
    for question_id, job_info in finished.items():
        if job_info["run_id"] is None:
            continue
        question = questions[question_id]
        with db.get_session() as session:
            counts = supervisor_counts(session.get(Run, job_info["run_id"]))
        counts["recovered"] = recovered_labels(question, labels, load(job_info["run_id"]))
        by_size[len(question["companies"])].append(counts)
    lines = ["## Supervisor activity (ours, repeat 0)", "", "Medians per run, with the total in brackets.", "",
             "| Companies | Runs | Follow-up rounds | Leads raised | Leads followed | Facts recovered after round 1 |",
             "|---|---|---|---|---|---|"]
    for size, runs in by_size.items():
        cells = []
        for key in ["follow_ups", "leads", "followed", "recovered"]:
            values = []
            total = 0
            for counts in runs:
                values.append(counts[key])
                total += counts[key]
            if values:
                cells.append(f"{statistics.median(values):g} ({total})")
            else:
                cells.append("no data")
        lines.append(f"| {size} | {len(runs)} | " + " | ".join(cells) + " |")
    return lines


if __name__ == "__main__":
    main()
