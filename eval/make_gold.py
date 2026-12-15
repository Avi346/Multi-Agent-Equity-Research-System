import csv
import json
import random
import re

from sqlmodel import select

from equity_research import config, db, normalise
from equity_research.agents import OTHER_BASIS
from equity_research.db import Document, Page, XbrlFact
from equity_research.tools import (
    MINUS_SIGNS,
    NUMBER,
    precision_in_quote,
    quote_on_page,
    squash,
)

GOLD_DIR = config.ROOT_DIR / "eval" / "gold"
TEST_PERIODS = ["FY26Q3", "FY26Q4", "FY27Q1", "FY27Q2"]
XBRL_METRICS = {"A": ["net_profit", "exceptional_items", "other_income"], "B": ["revenue"]}
# the planted claims are made from figures code can find on a results page; the row label must name the line
PLANT_METRICS = {"revenue": ["revenue", "income from operations"], "net_profit": ["profit"],
                 "exceptional_items": ["exceptional"]}
METRIC_LABELS = {"revenue": "Revenue from operations", "net_profit": "Net profit for the period",
                 "exceptional_items": "Exceptional items"}
# how a results page may write a figure filed in crore
PAGE_SCALES = {"crore": 1, "lakh": 100, "million": 10}
OTHER_UNIT = {"crore": "lakh", "lakh": "crore", "million": "lakh"}
ERROR_TYPES = ["wrong_year", "wrong_basis", "unit_scale", "off_by_10_percent", "wrong_column", "wrong_page"]
# errors write_claim's own checks must stop (quote not on the page, value not in the quote); the rest pass
# them, so only the blind verifier can catch them
STOPPED_BY_WRITE_CLAIM = ["wrong_page", "off_by_10_percent"]
PER_ERROR_TYPE = 17
UNCHANGED = 60
SEED = 2812


def read_jsonl(name: str) -> list[dict]:
    rows = []
    with open(GOLD_DIR / name, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_jsonl(name: str, rows: list[dict]) -> None:
    text = ""
    for row in rows:
        text += json.dumps(row, ensure_ascii=False) + "\n"
    (GOLD_DIR / name).write_text(text, encoding="utf-8")


def xbrl_facts(session, questions: list[dict]) -> list[dict]:
    # filed figures for every company and period a question asks about, on both bases
    facts = []
    seen = []
    for question in questions:
        for company in question["companies"]:
            for period in question["periods"]:
                for metric in XBRL_METRICS[question["type"]]:
                    key = (company, period, metric)
                    if key in seen:
                        continue
                    seen.append(key)
                    rows = session.exec(select(XbrlFact).where(XbrlFact.company == company,
                                                               XbrlFact.period == period, XbrlFact.metric == metric,
                                                               XbrlFact.checks_passed)
                                        .order_by(XbrlFact.basis)).all()
                    for row in rows:
                        facts.append({"id": f"X{len(facts) + 1:03d}", "company": company, "period": period,
                                      "basis": row.basis, "item": metric, "value": row.value_crore,
                                      "unit": "crore", "source": "xbrl_derivable"})
    return facts


def table_rows(tables_md: str) -> list[tuple[str, list[str]]]:
    # text-layer tables are stored as "cell | cell", tables read from images as markdown "| cell | cell |"
    rows = []
    for line in tables_md.splitlines():
        line = line.strip()
        if "|" not in line or re.fullmatch(r"[|\s:-]+", line):
            continue
        cells = []
        for cell in line.strip("|").split("|"):
            cells.append(cell.strip())
        rows.append((line, cells))
    return rows


def row_parts(cells: list[str]) -> tuple[str | None, list[int]]:
    # the label is the first cell with a word in it; the amounts are the number cells after it
    label = None
    amounts = []
    for position, cell in enumerate(cells):
        if label is None:
            if re.search(r"[A-Za-z]", cell):
                label = cell
            continue
        if re.fullmatch(rf"[{MINUS_SIGNS}]?{NUMBER}", cell):
            amounts.append(position)
    return label, amounts


def names_metric(label: str, metric: str) -> bool:
    for words in PLANT_METRICS[metric]:
        if words in label.lower():
            return True
    return False


def written_value(text: str) -> float:
    number = float(re.sub(r"[^\d.]", "", text))
    if text.startswith("(") or text[0] in MINUS_SIGNS:
        return -number
    return number


def decimals(text: str) -> int:
    plain = re.sub(r"[^\d.]", "", text)
    if "." in plain:
        return len(plain.split(".")[1])
    return 0


def shows(text: str, value_crore: float, scale: float) -> bool:
    # the page figure is the filed one, written in this scale and rounded to the decimals the page shows
    written = written_value(text)
    if (written < 0) != (value_crore < 0):
        return False
    allowed = 0.5 * 10 ** -decimals(text) + 1e-9
    return abs(abs(written) - abs(value_crore) * scale) <= allowed


def page_basis(text: str) -> str | None:
    # a results page names its basis in its title, which comes first; notes further down may mention both
    words = text.lower()
    consolidated = words.find("consolidated")
    standalone = re.search(r"stand[\s-]?alone", words)
    if standalone is None and consolidated == -1:
        return None
    if standalone is None:
        return "consolidated"
    if consolidated == -1 or standalone.start() < consolidated:
        return "standalone"
    return "consolidated"


def other_page(pages: list[Page], page_number: int, quote: str) -> int | None:
    # the nearest page of the same document that does not show the quote
    best = None
    for page in pages:
        if page.page_number == page_number or squash(quote) in squash(page.text + "\n" + page.tables_md):
            continue
        if best is None or abs(page.page_number - page_number) < abs(best - page_number):
            best = page.page_number
    return best


def find_figure(session, company: str, period: str, basis: str, metric: str, value_crore: float) -> dict | None:
    document = session.exec(select(Document).where(Document.company == company, Document.period == period,
                                                   Document.doc_type == "results")).first()
    if document is None or value_crore == 0:
        return None
    pages = session.exec(select(Page).where(Page.document_id == document.id).order_by(Page.page_number)).all()
    for page in pages:
        if page_basis(page.text) != basis:
            continue
        for line, cells in table_rows(page.tables_md):
            label, amounts = row_parts(cells)
            if label is None or not names_metric(label, metric):
                continue
            for position in amounts:
                for unit, scale in PAGE_SCALES.items():
                    if shows(cells[position], value_crore, scale):
                        return {"company": company, "period": period, "basis": basis, "metric": metric,
                                "value_crore": value_crore, "document": document.path, "page": page.page_number,
                                "quote": line, "cells": cells, "amounts": amounts, "position": position,
                                "unit": unit, "other_page": other_page(pages, page.page_number, line),
                                "other_basis_value": None}
    return None


def correct_claim(figure: dict) -> dict:
    # what an investigator would save for this figure: the value and unit as the page writes them
    label = METRIC_LABELS[figure["metric"]]
    return {"company": figure["company"], "period": figure["period"], "basis": figure["basis"],
            "metric_label": label, "statement": f"{figure['basis'].capitalize()} {label.lower()} for the quarter",
            "value": written_value(figure["cells"][figure["position"]]), "unit": figure["unit"],
            "document": figure["document"], "page": figure["page"], "quote": figure["quote"]}


def neighbour_amount(figure: dict) -> str | None:
    # the next column's figure in the same row, or the one before it
    cells = figure["cells"]
    amounts = figure["amounts"]
    index = amounts.index(figure["position"])
    for other in amounts[index + 1:] + list(reversed(amounts[:index])):
        if written_value(cells[other]) != written_value(cells[figure["position"]]):
            return cells[other]
    return None


def planted_claim(figure: dict, error: str, rng: random.Random) -> dict | None:
    claim = correct_claim(figure)
    if error == "wrong_year":
        claim["period"] = normalise.shift_quarter(figure["period"], -4)
    if error == "wrong_basis":
        # with no other filing, or the same figure on both bases, the flipped claim would not be wrong
        other = figure["other_basis_value"]
        if other is None or abs(other - figure["value_crore"]) < 0.005:
            return None
        claim["basis"] = OTHER_BASIS[figure["basis"]]
        claim["statement"] = f"{claim['basis'].capitalize()} {claim['metric_label'].lower()} for the quarter"
    if error == "unit_scale":
        claim["unit"] = OTHER_UNIT[figure["unit"]]
    if error == "off_by_10_percent":
        factor = rng.choice([0.9, 1.1])
        places = decimals(figure["cells"][figure["position"]])
        claim["value"] = round(claim["value"] * factor, places)
        # a small whole number can round back to itself (1 x 1.1 = 1), which would plant no error
        if claim["value"] == correct_claim(figure)["value"]:
            return None
    if error == "wrong_column":
        other = neighbour_amount(figure)
        if other is None:
            return None
        claim["value"] = written_value(other)
    if error == "wrong_page":
        if figure["other_page"] is None:
            return None
        claim["page"] = figure["other_page"]
    return claim


def held_out_companies() -> list[str]:
    companies = []
    with open(config.DATA_DIR / "manifest.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["split"] == "test" and row["company"] not in companies:
                companies.append(row["company"])
    return companies


def located_figures(session, companies: list[str]) -> tuple[list[dict], int]:
    figures = []
    tried = 0
    for company in companies:
        for period in TEST_PERIODS:
            for metric in PLANT_METRICS:
                facts = session.exec(select(XbrlFact).where(XbrlFact.company == company, XbrlFact.period == period,
                                                            XbrlFact.metric == metric, XbrlFact.checks_passed)
                                     .order_by(XbrlFact.basis)).all()
                by_basis = {}
                for fact in facts:
                    by_basis[fact.basis] = fact.value_crore
                for fact in facts:
                    tried += 1
                    figure = find_figure(session, company, period, fact.basis, metric, fact.value_crore)
                    if figure is not None:
                        figure["other_basis_value"] = by_basis.get(OTHER_BASIS[fact.basis])
                        figures.append(figure)
    return figures, tried


def planted_errors(figures: list[dict]) -> list[dict]:
    # each figure is used once; the error types take turns, and a figure that cannot carry the next type
    # (no other column, no other page) is offered the following one
    rng = random.Random(SEED)
    pool = list(figures)
    rng.shuffle(pool)
    order = ERROR_TYPES + ["none"]
    needed = {}
    for error in ERROR_TYPES:
        needed[error] = PER_ERROR_TYPE
    needed["none"] = UNCHANGED
    planted = []
    turn = 0
    for figure in pool:
        for step in range(len(order)):
            error = order[(turn + step) % len(order)]
            if needed[error] == 0:
                continue
            claim = planted_claim(figure, error, rng)
            if claim is None:
                continue
            expected = "wrong"
            if error == "none":
                expected = "correct"
            planted.append({"id": f"P{len(planted) + 1:03d}", "error": error, "expected": expected,
                            "xbrl_metric": figure["metric"], "xbrl_value_crore": figure["value_crore"], **claim})
            needed[error] -= 1
            turn += 1
            break
    return planted


def passes_write_checks(session, claim: dict) -> bool:
    document = session.exec(select(Document).where(Document.path == claim["document"])).first()
    page = session.exec(select(Page).where(Page.document_id == document.id,
                                           Page.page_number == claim["page"])).first()
    if page is None or not quote_on_page(claim["quote"], [page.text, page.tables_md]):
        return False
    return precision_in_quote(claim["value"], claim["quote"]) is not None


def layer_problems(session, planted: list[dict]) -> list[str]:
    problems = []
    for claim in planted:
        stopped = not passes_write_checks(session, claim)
        if stopped != (claim["error"] in STOPPED_BY_WRITE_CLAIM):
            problems.append(f"{claim['id']} ({claim['error']}): stopped by write_claim's checks = {stopped}")
    return problems


def main() -> None:
    with db.get_session() as session:
        questions = read_jsonl("questions.jsonl")
        facts = xbrl_facts(session, questions)
        write_jsonl("xbrl_facts.jsonl", facts)
        figures, tried = located_figures(session, held_out_companies())
        planted = planted_errors(figures)
        problems = layer_problems(session, planted)
    write_jsonl("planted_errors.jsonl", planted)
    counts = {}
    for claim in planted:
        counts[claim["error"]] = counts.get(claim["error"], 0) + 1
    print(f"{len(facts)} XBRL facts for {len(questions)} questions")
    print(f"figures found on a results page: {len(figures)} of {tried}")
    print(f"planted claims: {len(planted)} {counts}")
    companies = {}
    for claim in planted:
        companies[claim["company"]] = companies.get(claim["company"], 0) + 1
    print(f"planted claims by company: {companies}")
    print(f"claims not meeting write_claim's checks as intended: {len(problems)}")
    for problem in problems:
        print("  " + problem)


if __name__ == "__main__":
    main()
