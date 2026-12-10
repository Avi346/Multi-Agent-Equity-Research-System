from sqlmodel import Session

from equity_research import db, llm
from equity_research.agents import structured_answer
from equity_research.db import XbrlFact


def add_facts(engine, facts):
    with Session(engine) as session:
        for company, basis, period, value, passed in facts:
            session.add(XbrlFact(company=company, period=period, basis=basis, metric="net_profit",
                                 value_crore=value, checks_passed=passed))
        session.commit()


def no_llm(*args, **kwargs):
    raise AssertionError("the structured path must not call an LLM")


def test_net_profit_change_for_three_companies_needs_no_llm(toolbox, monkeypatch):
    monkeypatch.setattr(llm, "call_llm", no_llm)
    add_facts(db.engine, [
        ("hero", "consolidated", "FY27Q1", 1454.0, True), ("hero", "consolidated", "FY27Q2", 1861.0, True),
        ("indiacem", "consolidated", "FY27Q1", -50.0, True), ("indiacem", "consolidated", "FY27Q2", 25.0, True),
        ("jupiter", "standalone", "FY27Q1", 80.0, True), ("jupiter", "standalone", "FY27Q2", 60.0, True),
    ])

    answer = structured_answer(["hero", "indiacem", "jupiter"], "net_profit", ["FY27Q1", "FY27Q2"])

    changes = {}
    for row in answer["rows"]:
        changes[row["company"]] = (row["basis"], row["changes"]["FY27Q1->FY27Q2"])
    assert changes == {"hero": ("consolidated", 27.9917), "indiacem": ("consolidated", 150.0),
                       "jupiter": ("standalone", -25.0)}
    assert "| hero | consolidated | 1,454.00 | 1,861.00 | +28.0% |" in answer["table"]
    assert "| jupiter | standalone | 80.00 | 60.00 | -25.0% |" in answer["table"]


def test_missing_or_failed_facts_are_not_available(toolbox):
    add_facts(db.engine, [("hero", "consolidated", "FY27Q1", 1454.0, True),
                          ("hero", "consolidated", "FY27Q2", 1861.0, False)])

    answer = structured_answer(["hero", "nobody"], "net_profit", ["FY27Q1", "FY27Q2"])

    assert answer["rows"][0]["values"]["FY27Q2"] is None
    assert answer["rows"][0]["changes"]["FY27Q1->FY27Q2"] is None
    assert "| nobody | consolidated | not available | not available | not available |" in answer["table"]
