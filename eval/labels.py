import csv
import random
import re
import sys

from sqlmodel import select

from equity_research import compute, config, db, router
from equity_research.db import Document, Page, XbrlFact
from equity_research.tools import precision_in_quote, quote_on_page
from eval.make_gold import GOLD_DIR, held_out_companies, read_jsonl, write_jsonl

FACT_KEYS = ["id", "type", "company", "period", "basis", "item", "label", "value", "derived_value", "unit", "effect",
             "within", "document", "page", "quote", "alternatives", "note", "source", "reviewed"]
ITEMS = {"A": ["one_off", "none"],
         "B": ["volume", "price", "beds", "occupancy", "occupied_beds", "operational_beds"]}
EFFECTS = ["gain", "loss"]
# a one-off is either a part of the exceptional items line or outside it
WITHIN = ["", "exceptional_items"]
REVIEW_SHEET = "review.csv"
REVIEW_COLUMNS = ["id", "company", "period", "item", "label", "value", "unit", "document", "page", "quote", "note",
                  "ok", "fix"]
BLIND_SHEET = "blind_check.csv"
BLIND_COLUMNS = ["id", "company", "period", "label", "your_value", "your_unit", "your_document", "your_page"]
BLIND_SIZE = 20
SEED = 2813
# two labellers agree on a figure when they are within 0.5% of each other once the units are the same
AGREE_WITHIN = 0.005


def quote_problem(session, company: str, path: str, page_number: int, quote: str, value: float | None) -> str | None:
    document = session.exec(select(Document).where(Document.path == path)).first()
    if document is None:
        return f"no document {path}"
    if document.company != company:
        return f"{path} belongs to {document.company}"
    page = session.exec(select(Page).where(Page.document_id == document.id,
                                           Page.page_number == page_number)).first()
    if page is None:
        return f"no page {page_number} in {path}"
    if not quote_on_page(quote, [page.text, page.tables_md]):
        return f"quote is not on page {page_number} of {path}"
    if value is not None and precision_in_quote(value, quote) is None:
        return f"{value} is not in the quote"
    return None


def fact_problems(session, fact: dict, companies: list[str]) -> list[str]:
    problems = []
    for key in FACT_KEYS:
        if key not in fact:
            problems.append(f"missing {key}")
    if problems:
        return problems
    if fact["type"] not in ITEMS or fact["item"] not in ITEMS[fact["type"]]:
        problems.append(f"{fact['item']} is not a type {fact['type']} item")
    if fact["company"] not in companies:
        problems.append(f"{fact['company']} is not a test company")
    if re.fullmatch(r"FY\d{2}Q[1-4]", fact["period"]) is None:
        problems.append(f"{fact['period']} is not a quarter")
    if fact["item"] == "one_off" and fact["effect"] not in EFFECTS:
        problems.append("a one-off needs the effect gain or loss")
    if fact["item"] == "one_off" and compute.unit_parts(fact["unit"], True)[1] != "rs":
        problems.append(f"a one-off must be an amount in rupees, not {fact['unit']}")
    if fact["within"] not in WITHIN:
        problems.append(f"within must be one of {WITHIN}")
    if fact["value"] is None and fact["note"] == "":
        problems.append("a label with no value needs a note saying why")
    if fact["quote"] != "":
        problem = quote_problem(session, fact["company"], fact["document"], fact["page"], fact["quote"], fact["value"])
        if problem is not None:
            problems.append(problem)
    elif fact["value"] is not None:
        problems.append("a value needs a quote")
    for other in fact["alternatives"]:
        problem = quote_problem(session, fact["company"], other["document"], other["page"], other["quote"],
                                other["value"])
        if problem is not None:
            problems.append("alternative: " + problem)
    return problems


def figure(fact: dict) -> float | None:
    # a quarter the filings do not state can still be worked out in code from figures they do state
    if fact["value"] is not None:
        return fact["value"]
    return fact["derived_value"]


def in_crore(value: float, unit: str) -> float:
    multiplier = compute.unit_parts(unit, True)[0]
    return value * multiplier / 10**7


def filed_exceptional(session, company: str, period: str, basis: str) -> float | None:
    row = session.exec(select(XbrlFact).where(XbrlFact.company == company, XbrlFact.period == period,
                                              XbrlFact.metric == "exceptional_items", XbrlFact.basis == basis,
                                              XbrlFact.checks_passed)).first()
    if row is None:
        return None
    return row.value_crore


def one_off_items(session, company: str, periods: list[str], facts: list[dict]) -> list[dict]:
    # exceptional items count at the filed total, which the labels only explain (a note does not always name
    # every part); one-offs outside that line count at their labelled amounts
    basis = compute.profit_basis(session, company, periods)
    items = []
    for period in periods:
        filed = filed_exceptional(session, company, period, basis)
        if filed is None or filed == 0:
            continue
        effect = "gain"
        if filed < 0:
            effect = "loss"
        items.append({"company": company, "period": period, "value": filed, "effect": effect})
    for fact in facts:
        if fact["company"] != company or fact["period"] not in periods:
            continue
        if fact["item"] != "one_off" or fact["within"] != "" or figure(fact) is None:
            continue
        # like the lead's picks, a one-off counts only on the basis profit is measured on
        if fact["basis"] != basis:
            continue
        items.append({"company": company, "period": fact["period"], "value": in_crore(figure(fact), fact["unit"]),
                      "effect": fact["effect"]})
    return items


def type_b_items(facts: list[dict]) -> list[dict]:
    items = []
    for fact in facts:
        if fact["type"] == "B":
            items.append({"company": fact["company"], "period": fact["period"], "input": fact["item"],
                          "value": figure(fact), "unit": fact["unit"]})
    return items


def expected_answer(session, question: dict, facts: list[dict]) -> dict:
    # the gold answer is the system's own maths run on the hand labels and the checked XBRL figures
    results = []
    answerable = True
    for company in question["companies"]:
        if question["type"] == "A":
            items = one_off_items(session, company, question["periods"], facts)
            result = compute.type_a(session, company, question["periods"], items)
            for pair in result["pairs"]:
                if pair["profit_change"] is None:
                    answerable = False
        else:
            result = compute.type_b(session, company, question["periods"], type_b_items(facts))
            if result["problems"]:
                answerable = False
            for pair in result["pairs"]:
                if pair["problems"]:
                    answerable = False
        results.append(result)
    return {"id": question["id"], "answerable": answerable, "results": results}


def exceptional_mismatches(session, facts: list[dict]) -> list[str]:
    # the labelled parts of a quarter's exceptional items should add up to the filed total; a gap is shown for
    # a look by hand, since a note does not always explain every part
    totals = {}
    for fact in facts:
        if fact["within"] != "exceptional_items" or figure(fact) is None:
            continue
        amount = abs(in_crore(figure(fact), fact["unit"]))
        if fact["effect"] == "loss":
            amount = -amount
        key = (fact["company"], fact["period"])
        totals[key] = totals.get(key, 0.0) + amount
    mismatches = []
    for (company, period), total in totals.items():
        filed = filed_exceptional(session, company, period, "consolidated")
        if filed is None or abs(filed - total) > 0.02:
            filed_text = "none filed"
            if filed is not None:
                filed_text = f"filed {filed}"
            mismatches.append(f"{company} {period}: labelled parts add up to {round(total, 2)} crore, {filed_text}")
    return mismatches


def other_file_problems(session, questions: list[dict], companies: list[str]) -> list[str]:
    problems = []
    main_ids = []
    for question in questions:
        if question["set"] == "main":
            main_ids.append(question["id"])
    rubric_ids = []
    for rubric in read_jsonl("conclusions.jsonl"):
        rubric_ids.append(rubric["id"])
        if rubric["id"] not in main_ids or len(rubric["points"]) == 0:
            problems.append(f"conclusions {rubric['id']}: not a main question, or no points")
    for question_id in main_ids:
        if question_id not in rubric_ids:
            problems.append(f"conclusions: no rubric for {question_id}")
    for question in read_jsonl("freeform.jsonl"):
        for company in question["companies"]:
            if company not in companies:
                problems.append(f"freeform {question['id']}: {company} is not a test company")
        if not question["not_disclosed"] and len(question["key_facts"]) == 0:
            problems.append(f"freeform {question['id']}: no key facts")
        for fact in question["key_facts"]:
            problem = quote_problem(session, question["companies"][0], fact["document"], fact["page"], fact["quote"],
                                    fact["value"])
            if problem is not None:
                problems.append(f"freeform {question['id']}: {problem}")
    known = router.manifest_companies()
    for question in read_jsonl("routing.jsonl"):
        expected = question["expected"]
        if expected["route"] not in router.ROUTES:
            problems.append(f"routing {question['id']}: unknown route {expected['route']}")
        for company in expected["companies"]:
            if company not in known:
                problems.append(f"routing {question['id']}: {company} is not in the data")
    return problems


def coverage_problems(session, questions: list[dict], facts: list[dict]) -> list[str]:
    # every quarter a question asks about needs labels, also when the answer is "not disclosed": for A its
    # one-offs or "none", for B each figure its sector's formula uses
    labelled = []
    for fact in facts:
        labelled.append((fact["type"], fact["company"], fact["period"], fact["item"]))
    problems = []
    for question in questions:
        for company in question["companies"]:
            inputs = []
            sector = compute.company_sector(session, company)
            if question["type"] == "B" and sector in config.SECTOR_FORMULAS:
                inputs = list(config.SECTOR_FORMULAS[sector]["inputs"])
            for period in question["periods"]:
                found = []
                if question["type"] == "A":
                    for item in ["one_off", "none"]:
                        if ("A", company, period, item) in labelled:
                            found.append(item)
                    if len(found) != 1:
                        problems.append(f"{company} {period}: needs one-off labels or 'none', has {found}")
                    continue
                for name in inputs:
                    if ("B", company, period, name) not in labelled:
                        problems.append(f"{company} {period}: no label for {name}")
    unique = []
    for problem in problems:
        if problem not in unique:
            unique.append(problem)
    return unique


def write_sheet(name: str, columns: list[str], rows: list[dict]) -> bool:
    # a sheet that exists may already hold the reviewer's marks, so it is never written over
    path = GOLD_DIR / name
    if path.exists():
        return False
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return True


def read_sheet(name: str) -> list[dict]:
    with open(GOLD_DIR / name, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def shown_value(fact: dict) -> str:
    if fact["value"] is not None:
        return str(fact["value"])
    if fact["derived_value"] is not None:
        return f"not stated (works out to {fact['derived_value']})"
    return "not disclosed"


def review_rows(facts: list[dict]) -> list[dict]:
    rows = []
    for fact in facts:
        rows.append({"id": fact["id"], "company": fact["company"], "period": fact["period"], "item": fact["item"],
                     "label": fact["label"], "value": shown_value(fact), "unit": fact["unit"],
                     "document": fact["document"], "page": fact["page"], "quote": fact["quote"], "note": fact["note"],
                     "ok": "", "fix": ""})
    return rows


def blind_rows(facts: list[dict]) -> list[dict]:
    # "none" labels are left out: their label would give the answer away
    pool = []
    for fact in facts:
        if fact["item"] != "none":
            pool.append(fact)
    picked = random.Random(SEED).sample(pool, min(BLIND_SIZE, len(pool)))
    rows = []
    for fact in sorted(picked, key=fact_id):
        rows.append({"id": fact["id"], "company": fact["company"], "period": fact["period"], "label": fact["label"],
                     "your_value": "", "your_unit": "", "your_document": "", "your_page": ""})
    return rows


def fact_id(fact: dict) -> str:
    return fact["id"]


def apply_review(facts: list[dict]) -> list[str]:
    marks = {}
    for row in read_sheet(REVIEW_SHEET):
        marks[row["id"]] = row["ok"].strip().lower()
    to_fix = []
    for fact in facts:
        mark = ""
        if fact["id"] in marks:
            mark = marks[fact["id"]]
        fact["reviewed"] = mark in ["y", "yes", "ok"]
        # anything else written in the column is read as "needs a fix", never as approval
        if mark != "" and not fact["reviewed"]:
            to_fix.append(fact["id"])
    return to_fix


def same_amount(first: float, first_unit: str, second: float, second_unit: str) -> bool:
    # signs are left out: a bracketed amount and the same amount without brackets name the same one-off
    first_scale, first_rest = compute.unit_parts(first_unit, True)
    second_scale, second_rest = compute.unit_parts(second_unit, True)
    if first_rest != second_rest:
        return False
    first_amount = abs(first * first_scale)
    second_amount = abs(second * second_scale)
    return abs(first_amount - second_amount) <= AGREE_WITHIN * max(first_amount, second_amount)


def agreement(facts: list[dict]) -> tuple[int, list[str]]:
    by_id = {}
    for fact in facts:
        by_id[fact["id"]] = fact
    answered = 0
    differences = []
    for row in read_sheet(BLIND_SHEET):
        text = row["your_value"].strip().lower().replace(",", "").strip("()")
        if text == "":
            continue
        answered += 1
        if row["id"] not in by_id:
            differences.append(f"{row['id']}: no draft label with this id")
            continue
        fact = by_id[row["id"]]
        gold = figure(fact)
        if text == "not disclosed":
            same = fact["value"] is None
        elif re.fullmatch(r"-?\d+(\.\d+)?", text) is None:
            same = False
        else:
            same = gold is not None and same_amount(gold, fact["unit"], float(text), row["your_unit"])
        if not same:
            differences.append(f"{row['id']}: draft {shown_value(fact)} {fact['unit']}, "
                               f"yours {row['your_value']} {row['your_unit']}")
    return answered, differences


def check() -> None:
    facts = read_jsonl("pdf_facts.jsonl")
    questions = read_jsonl("questions.jsonl")
    companies = held_out_companies()
    problems = []
    with db.get_session() as session:
        for fact in facts:
            for problem in fact_problems(session, fact, companies):
                problems.append(f"{fact['id']}: {problem}")
        problems += other_file_problems(session, questions, companies)
        problems += coverage_problems(session, questions, facts)
        mismatches = exceptional_mismatches(session, facts)
        answers = []
        for question in questions:
            answers.append(expected_answer(session, question, facts))
    for question, answer in zip(questions, answers, strict=True):
        question["answerable"] = answer["answerable"]
    write_jsonl("questions.jsonl", questions)
    write_jsonl("expected.jsonl", answers)
    if write_sheet(REVIEW_SHEET, REVIEW_COLUMNS, review_rows(facts)):
        print(f"wrote eval/gold/{REVIEW_SHEET}")
    if write_sheet(BLIND_SHEET, BLIND_COLUMNS, blind_rows(facts)):
        print(f"wrote eval/gold/{BLIND_SHEET}")
    not_answerable = []
    for answer in answers:
        if not answer["answerable"]:
            not_answerable.append(answer["id"])
    print(f"{len(facts)} hand labels, {len(problems)} problems")
    for problem in problems:
        print("  " + problem)
    print(f"exceptional items whose labelled parts differ from the filed total: {len(mismatches)}")
    for mismatch in mismatches:
        print("  " + mismatch)
    print(f"questions the filings cannot fully answer: {not_answerable}")


def main() -> None:
    command = "check"
    if len(sys.argv) > 1:
        command = sys.argv[1]
    if command == "check":
        check()
        return
    facts = read_jsonl("pdf_facts.jsonl")
    if command == "review":
        to_fix = apply_review(facts)
        write_jsonl("pdf_facts.jsonl", facts)
        reviewed = 0
        for fact in facts:
            if fact["reviewed"]:
                reviewed += 1
        print(f"{reviewed} of {len(facts)} labels marked ok; to fix: {to_fix}")
        return
    if command == "agreement":
        answered, differences = agreement(facts)
        print(f"blind check: {answered - len(differences)} of {answered} answered labels agree")
        for difference in differences:
            print("  " + difference)
        return
    print("usage: labels.py [check | review | agreement]")


if __name__ == "__main__":
    main()
