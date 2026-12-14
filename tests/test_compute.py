from equity_research import compute, db
from equity_research.db import XbrlFact


def add_profit(company, period, basis, value):
    with db.get_session() as session:
        session.add(XbrlFact(company=company, period=period, basis=basis, metric="net_profit", value_crore=value))
        session.commit()


def item(period, value, effect, company="hero"):
    return {"claim": 1, "company": company, "period": period, "value": value, "effect": effect}


def test_type_a_splits_the_profit_change(toolbox):
    add_profit("hero", "FY26Q2", "consolidated", 100.0)
    add_profit("hero", "FY27Q2", "consolidated", 150.0)
    # a loss written as a negative number counts the same as one written as positive
    items = [item("FY27Q2", 30.0, "gain"), item("FY26Q2", -6.01, "loss"), item("FY27Q2", 99.0, "gain", "tvsmotor")]

    with db.get_session() as session:
        result = compute.type_a(session, "hero", ["FY26Q2", "FY27Q2"], items)

    pair = result["pairs"][0]
    assert result["basis"] == "consolidated"
    assert (pair["one_offs_from"], pair["one_offs_to"], pair["one_off_change"]) == (-6.01, 30.0, 36.01)
    assert (pair["profit_change"], pair["profit_change_pct"]) == (50.0, 50.0)
    assert (pair["underlying_change"], pair["one_off_share"]) == (13.99, 72.02)


def test_no_share_when_profit_did_not_change_or_is_missing(toolbox):
    add_profit("hero", "FY26Q2", "standalone", -20.0)
    add_profit("hero", "FY27Q1", "standalone", -20.0)
    items = [item("FY27Q1", 5.0, "gain")]

    with db.get_session() as session:
        result = compute.type_a(session, "hero", ["FY26Q2", "FY27Q1", "FY27Q2"], items)

    # no consolidated figures, so standalone is used; one row per pair of periods
    first, second = result["pairs"]
    assert result["basis"] == "standalone"
    assert (first["profit_change"], first["one_off_share"], first["profit_change_pct"]) == (0.0, None, None)
    assert (second["profit_change"], second["one_off_change"], second["one_off_share"]) == (None, -5.0, None)


def test_numbers_must_come_from_the_allowed_values():
    allowed = [6.01, 1203.5, -397.0, 72.0213]
    text = ("Profit rose in Q2 FY27 and FY2026-27 (claim 12, claims 3 and 4) by 72%, helped by a 6 crore item "
            "and a 397 crore fall elsewhere; profit was 1,203.50 crore, 72.02% and 6.0 crore, not 400 or 400.")
    assert compute.check_numbers(text, allowed) == ["400"]
    assert compute.check_numbers("A share of 72.03%.", allowed) == ["72.03"]
    assert compute.check_numbers("A gain of 397, then 400, then 1,203.5.", allowed) == ["400"]
    # 2.675 is stored as 2.67499..., so round() gives 2.67, but 2.68 is a fair rounding too
    assert compute.check_numbers("Up 2.67% or 2.68%, not 2.69%.", [2.675]) == ["2.69"]


def test_removing_a_number_leaves_labels_and_citations():
    text = "In FY27 the gain was 27 crore [claim 27], up 12%."
    assert compute.remove_numbers(text, ["27", "12"]) == ("In FY27 the gain was [number removed] crore [claim 27], "
                                                         "up [number removed]%.")
    assert compute.remove_numbers("Gains of 397, 397.5 and 1,397.", ["397"]) == ("Gains of [number removed], 397.5 "
                                                                                 "and 1,397.")
