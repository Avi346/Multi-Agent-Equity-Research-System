import csv
import json
import random
import re
from pathlib import Path

from equity_research import config, db
from equity_research.db import Document, Page
from eval import make_gold

GOLD_DIR = Path(__file__).parent.parent / "eval" / "gold"
LAKH_PAGE = ("| Particulars | Quarter ended 30.09.2026 | Quarter ended 30.06.2026 | Quarter ended 30.09.2025 |\n"
             "|---|---|---|---|\n"
             "| 1 | Revenue from operations | 14,68,743.00 | 12,99,882.00 | 12,12,637.00 |\n"
             "| 5 | Exceptional items | - | - | - |\n"
             "| 9 | Net profit / (loss) for the period | (1,20,350.00) | 98,000.00 | 91,000.00 |\n"
             "| 10 | Basic EPS (Rs) | 12.50 | 10.10 | 9.80 |")
CRORE_PAGE = ("| Particulars | Q2 FY27 | Q1 FY27 |\n"
              "| Revenue from operations | 14,970.50 | 13,126.35 |\n"
              "| Exceptional items | 12.50 | 0.00 |")


def add_results(session):
    document = Document(company="acme", sector="autos", fy_end="March", period="FY27Q2", doc_type="results",
                        path="data/raw/acme/FY27Q2/results.pdf", num_pages=3)
    session.add(document)
    session.commit()
    session.add(Page(document_id=document.id, page_number=1, tables_md=LAKH_PAGE,
                     text="Statement of standalone unaudited financial results (Rs in lakh)"))
    session.add(Page(document_id=document.id, page_number=2, tables_md=CRORE_PAGE,
                     text="Statement of consolidated unaudited financial results (Rs crore). Notes on standalone."))
    session.add(Page(document_id=document.id, page_number=3, text="Notes to the standalone and consolidated results"))
    session.commit()


def test_a_filed_figure_is_found_on_its_page_in_the_page_scale(toolbox):
    with db.get_session() as session:
        add_results(session)
        figure = make_gold.find_figure(session, "acme", "FY27Q2", "standalone", "revenue", 14687.43)
        assert (figure["page"], figure["unit"], figure["cells"][figure["position"]]) == (1, "lakh", "14,68,743.00")
        assert figure["quote"] == "| 1 | Revenue from operations | 14,68,743.00 | 12,99,882.00 | 12,12,637.00 |"
        assert figure["other_page"] == 2
        figure = make_gold.find_figure(session, "acme", "FY27Q2", "consolidated", "revenue", 14970.5)
        assert (figure["page"], figure["unit"]) == (2, "crore")
        # a loss must be written as one; a profit of the same size is not this row
        assert make_gold.find_figure(session, "acme", "FY27Q2", "standalone", "net_profit", -1203.5)["page"] == 1
        assert make_gold.find_figure(session, "acme", "FY27Q2", "standalone", "net_profit", 1203.5) is None
        # 12.50 is also Basic EPS on the standalone page, but only a row named "exceptional" can match
        assert make_gold.find_figure(session, "acme", "FY27Q2", "standalone", "exceptional_items", 12.5) is None
        assert make_gold.find_figure(session, "acme", "FY27Q2", "consolidated", "exceptional_items", 12.5)["page"] == 2
        assert make_gold.find_figure(session, "acme", "FY27Q2", "consolidated", "exceptional_items", 0.0) is None
        assert make_gold.find_figure(session, "acme", "FY26Q3", "standalone", "revenue", 14687.43) is None


def test_each_planted_error_changes_one_thing(toolbox):
    with db.get_session() as session:
        add_results(session)
        figure = make_gold.find_figure(session, "acme", "FY27Q2", "standalone", "revenue", 14687.43)
    figure["other_basis_value"] = 14970.5
    correct = make_gold.correct_claim(figure)
    assert correct == {"company": "acme", "period": "FY27Q2", "basis": "standalone",
                       "metric_label": "Revenue from operations",
                       "statement": "Standalone revenue from operations for the quarter", "value": 1468743.0,
                       "unit": "lakh", "document": "data/raw/acme/FY27Q2/results.pdf", "page": 1,
                       "quote": figure["quote"]}
    rng = random.Random(1)
    changed = {}
    for error in make_gold.ERROR_TYPES:
        claim = make_gold.planted_claim(figure, error, rng)
        differences = []
        for key in correct:
            if claim[key] != correct[key]:
                differences.append(key)
        changed[error] = differences
    assert changed == {"wrong_year": ["period"], "wrong_basis": ["basis", "statement"], "unit_scale": ["unit"],
                       "off_by_10_percent": ["value"], "wrong_column": ["value"], "wrong_page": ["page"]}
    assert make_gold.planted_claim(figure, "wrong_year", rng)["period"] == "FY26Q2"
    assert make_gold.planted_claim(figure, "unit_scale", rng)["unit"] == "crore"
    assert make_gold.planted_claim(figure, "wrong_column", rng)["value"] == 1299882.0
    assert make_gold.planted_claim(figure, "off_by_10_percent", rng)["value"] in [1321868.7, 1615617.3]


def test_error_types_take_turns_and_skip_figures_that_cannot_carry_them(monkeypatch):
    monkeypatch.setattr(make_gold, "PER_ERROR_TYPE", 2)
    monkeypatch.setattr(make_gold, "UNCHANGED", 3)
    figures = []
    for number in range(30):
        cells = ["Revenue from operations", f"{1000 + number}.00", f"{900 + number}.00"]
        amounts = [1, 2]
        if number % 2 == 0:
            amounts = [1]
        other_page = 2
        if number % 3 == 0:
            other_page = None
        figures.append({"company": "acme", "period": "FY27Q2", "basis": "standalone", "metric": "revenue",
                        "value_crore": 1000.0 + number, "document": "acme.pdf", "page": 1,
                        "quote": "| " + " | ".join(cells) + " |", "cells": cells, "amounts": amounts,
                        "position": 1, "unit": "crore", "other_page": other_page, "other_basis_value": 5.0})
    planted = make_gold.planted_errors(figures)
    counts = {}
    used = []
    for claim in planted:
        counts[claim["error"]] = counts.get(claim["error"], 0) + 1
        assert claim["quote"] not in used
        used.append(claim["quote"])
    assert counts == {"wrong_year": 2, "wrong_basis": 2, "unit_scale": 2, "off_by_10_percent": 2,
                      "wrong_column": 2, "wrong_page": 2, "none": 3}
    assert planted == make_gold.planted_errors(figures)


def read_gold(name):
    rows = []
    for line in (GOLD_DIR / name).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def has_fields(row, fields):
    for name in fields:
        if name not in row:
            return False
    return True


def test_the_questions_are_on_test_companies_and_well_formed():
    splits = {}
    sectors = {}
    with open(config.DATA_DIR / "manifest.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            splits[row["company"]] = row["split"]
            sectors[row["company"]] = row["sector"]
    questions = read_gold("questions.jsonl")
    ids = []
    counts = {}
    groups = {}
    for question in questions:
        assert has_fields(question, ["id", "type", "set", "group", "companies", "periods", "question",
                                     "difficulty", "answerable", "notes"]), question
        assert question["id"] not in ids
        ids.append(question["id"])
        assert question["type"] in ["A", "B"] and question["set"] in ["main", "scaling"]
        assert question["difficulty"] in ["normal", "hard"] and question["answerable"] in [None, True, False]
        for company in question["companies"]:
            assert splits[company] == "test", question["id"]
        assert len(question["periods"]) == 2
        for period in question["periods"]:
            assert re.fullmatch(r"FY\d{2}Q[1-4]", period), question["id"]
        assert question["periods"][0] < question["periods"][1]
        assert question["periods"][0] in question["question"] and question["periods"][1] in question["question"]
        key = (question["set"], question["type"])
        counts[key] = counts.get(key, 0) + 1
        if question["set"] == "scaling":
            groups.setdefault(question["group"], []).append(question["companies"])
    assert counts[("main", "A")] == 8 and counts[("main", "B")] == 8
    assert len(groups) == 4
    for members in groups.values():
        assert [len(members[0]), len(members[1]), len(members[2])] == [1, 3, 5]
        assert members[0] == members[1][:1] and members[1] == members[2][:3]
        sector_names = []
        for company in members[2]:
            if sectors[company] not in sector_names:
                sector_names.append(sectors[company])
        assert len(sector_names) == 1


def test_generated_gold_files_are_well_formed():
    question_keys = []
    for question in read_gold("questions.jsonl"):
        for company in question["companies"]:
            for period in question["periods"]:
                question_keys.append((company, period))
    facts = read_gold("xbrl_facts.jsonl")
    assert facts
    for fact in facts:
        assert has_fields(fact, ["id", "company", "period", "basis", "item", "value", "unit", "source"])
        assert (fact["company"], fact["period"]) in question_keys and fact["source"] == "xbrl_derivable"
        assert fact["basis"] in ["standalone", "consolidated"] and isinstance(fact["value"], float)
    planted = read_gold("planted_errors.jsonl")
    counts = {}
    for claim in planted:
        assert has_fields(claim, ["id", "error", "expected", "xbrl_metric", "xbrl_value_crore", "company", "period",
                                  "basis", "metric_label", "statement", "value", "unit", "document", "page",
                                  "quote"])
        assert claim["error"] in make_gold.ERROR_TYPES + ["none"]
        assert (claim["expected"] == "correct") == (claim["error"] == "none")
        counts[claim["error"]] = counts.get(claim["error"], 0) + 1
    assert counts["none"] == make_gold.UNCHANGED
    for error in make_gold.ERROR_TYPES:
        assert counts[error] == make_gold.PER_ERROR_TYPE


def test_a_page_takes_the_basis_named_first():
    assert make_gold.page_basis("Statement of Consolidated results ... notes: standalone figures") == "consolidated"
    assert make_gold.page_basis("STAND-ALONE results; consolidated results follow") == "standalone"
    assert make_gold.page_basis("Notes to the results") is None


def test_rows_are_read_with_or_without_outer_pipes():
    rows = make_gold.table_rows("Particulars | Q1 | Q2\n2 | Revenue from Operations | 13,896.08 | 12,807.63\n"
                                "|---|---|\n| a. | Income from operations | (16.23) | 34.90 |\nNo pipes here")
    assert rows == [("Particulars | Q1 | Q2", ["Particulars", "Q1", "Q2"]),
                    ("2 | Revenue from Operations | 13,896.08 | 12,807.63",
                     ["2", "Revenue from Operations", "13,896.08", "12,807.63"]),
                    ("| a. | Income from operations | (16.23) | 34.90 |",
                     ["a.", "Income from operations", "(16.23)", "34.90"])]
    assert make_gold.row_parts(rows[1][1]) == ("Revenue from Operations", [2, 3])
    assert make_gold.names_metric("Income from operations", "revenue")
    assert not make_gold.names_metric("Other income", "revenue")


def test_a_change_that_rounds_back_to_the_same_figure_plants_nothing():
    cells = ["Exceptional items", "1", "3"]
    figure = {"company": "acme", "period": "FY27Q2", "basis": "standalone", "metric": "exceptional_items",
              "value_crore": 1.0, "document": "acme.pdf", "page": 1, "quote": "Exceptional items | 1 | 3",
              "cells": cells, "amounts": [1, 2], "position": 1, "unit": "crore", "other_page": None,
              "other_basis_value": 1.0}
    assert make_gold.planted_claim(figure, "off_by_10_percent", random.Random(1)) is None
    assert make_gold.planted_claim(figure, "wrong_page", random.Random(1)) is None
    assert make_gold.planted_claim(figure, "wrong_column", random.Random(1))["value"] == 3.0
    # the same figure on both bases, or no other filing: flipping the basis plants no error
    assert make_gold.planted_claim(figure, "wrong_basis", random.Random(1)) is None
    figure["other_basis_value"] = None
    assert make_gold.planted_claim(figure, "wrong_basis", random.Random(1)) is None
