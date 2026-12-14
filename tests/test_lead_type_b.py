import json

from equity_research import compute, db, lead, llm, report
from equity_research.db import Claim, Document, Run

PERIODS = ["FY27Q1", "FY27Q2"]


def add_claim(company, period, value, unit="lakh units", kind="numeric", status="verified", basis=None,
              source="pdf"):
    with db.get_session() as session:
        claim = Claim(run_id=1, company=company, kind=kind, statement=f"Sales volume {period}",
                      metric_label="sales volume", value=value, unit=unit, period=period, document_id=1, page=1,
                      quote="Vehicles sold", precision=1, status=status, basis=basis, source=source)
        session.add(claim)
        session.commit()
        return claim.id


def set_up_run(companies):
    with db.get_session() as session:
        session.add(Document(company="acme", sector="it", fy_end="March", period="FY27Q2", doc_type="results",
                             path="acme.pdf", num_pages=1))
        run = session.get(Run, 1)
        run.question = "Was revenue growth from volume or price?"
        run.companies = companies
        run.periods = PERIODS
        run.config = {"verify": True}
        session.add(run)
        session.commit()


def claims_by_id():
    with db.get_session() as session:
        claims = lead.usable_claims(session, session.get(Run, 1))
    by_id = {}
    for claim in claims:
        by_id[claim.id] = claim
    return by_id


def fake_lead(replies):
    def call(provider, model, messages, agent=None, **kwargs):
        return {"content": replies.pop(0)}
    return call


def figures(*pairs):
    items = []
    for claim_id, name in pairs:
        items.append({"claim": claim_id, "input": name})
    return json.dumps({"figures": items})


def test_the_figure_pick_is_checked_by_code(toolbox):
    set_up_run(["hero", "acme"])
    q1 = add_claim("hero", "FY27Q1", 15.0)
    q2 = add_claim("hero", "FY27Q2", 16.5)
    q2_again = add_claim("hero", "FY27Q2", 16.5)
    old = add_claim("hero", "FY26Q4", 14.0)
    hidden = add_claim("hero", "FY27Q1", None, unit=None, kind="not_disclosed")
    other = add_claim("acme", "FY27Q2", 3.0)
    with db.get_session() as session:
        inputs = lead.company_inputs(session, ["hero", "acme"])

    good = {"figures": [{"claim": q1, "input": "volume"}, {"claim": q2, "input": "volume"}]}
    assert lead.figure_errors(good, claims_by_id(), inputs, PERIODS) == []
    bad = {"figures": [{"claim": q1, "input": "price"}, {"claim": hidden, "input": "volume"},
                       {"claim": old, "input": "volume"}, {"claim": q2, "input": "volume"},
                       {"claim": q2, "input": "volume"}, {"claim": q2_again, "input": "volume"},
                       {"claim": other, "input": "volume"}, "volume"]}
    assert lead.figure_errors(bad, claims_by_id(), inputs, PERIODS) == [
        "Item 1: input for hero must be one of: volume.",
        f"Item 2: claim {hidden} is not a single figure.",
        f"Item 3: claim {old} is for FY26Q4, not one of the periods asked about.",
        f"Item 5: claim {q2} is picked twice.",
        "Item 6: volume for hero in FY27Q2 is already picked; pick one finding for each figure.",
        "Item 7: acme has no volume x price formula, so pick nothing for it.",
        "Item 8 must be an object with claim and input."]
    assert lead.figure_errors(None, claims_by_id(), inputs, PERIODS) == [
        'The reply must be JSON with a "figures" list (it may be empty).']


def test_a_type_b_run_gives_the_split_and_the_report(toolbox, project_dir, monkeypatch):
    set_up_run(["hero"])
    q1 = add_claim("hero", "FY27Q1", 15.0)
    q2 = add_claim("hero", "FY27Q2", 16.5)
    conclusion = (f"Hero sold 10% more vehicles [claim {q2}] and the price per vehicle rose 11.27%, so 47.17% of "
                  "the change came from volume.")
    monkeypatch.setattr(llm, "call_llm", fake_lead([figures((q1, "volume"), (q2, "volume")), conclusion]))

    result = lead.run_lead(1, "B")
    report.make_report(1)

    pair = result["results"][0]["pairs"][0]
    assert (pair["volume_share"], pair["price_share"], result["first_draft_problems"]) == (47.1681, 52.8319, [])
    with db.get_session() as session:
        run = session.get(Run, 1)
    assert ("| hero | FY27Q1 to FY27Q2 | 1,500,000 to 1,650,000 units | +10.00% | 80,000 to 89,014.73 rupees per "
            "unit | +11.27% | +47.17% | +52.83% | 12,000.00 to 14,687.43 (+22.40%, standalone) |") in run.report
    assert f"Figures used: claim {q1} (hero FY27Q1 volume), claim {q2} (hero FY27Q2 volume)." in run.report
    assert run.report_data["question_type"] == "B" and run.report_data["figures"] == result["figures"]


def test_a_missing_quarter_and_a_rejected_pick(toolbox, project_dir, monkeypatch):
    set_up_run(["hero"])
    q2 = add_claim("hero", "FY27Q2", 16.5)
    monkeypatch.setattr(llm, "call_llm", fake_lead([figures((q2, "volume")), "No split could be made."]))

    result = lead.run_lead(1, "B")
    report.make_report(1)

    with db.get_session() as session:
        text = session.get(Run, 1).report
    assert result["results"][0]["pairs"][0]["problems"] == ["no figure for volume in FY27Q1 (not disclosed or not found)"]
    assert "- hero, FY27Q1 to FY27Q2: no split, because no figure for volume in FY27Q1 (not disclosed or not found)." in text
    assert f"Figures used: none. Picked but not used, as their pair had no split: claim {q2} (hero FY27Q2 volume)." in text
    assert "| n/a to n/a units | n/a | n/a to n/a rupees per unit |" in text
    assert report.range_text(None, None, "") == "n/a to n/a"
    assert report.range_text(2.0, 2.5, "MTPA") == "2 to 2.50 MTPA"

    monkeypatch.setattr(llm, "call_llm", fake_lead([figures((q2, "price")), figures((q2, "price")), "Nothing."]))
    result = lead.run_lead(1, "B")
    report.make_report(1)
    with db.get_session() as session:
        text = session.get(Run, 1).report
    assert result["results"] == [] and result["pick_errors"] == ["Item 1: input for hero must be one of: volume."]
    assert "The lead's pick of figures was rejected, so none were used" in text


def test_computed_crore_and_mixed_basis_picks_are_refused(toolbox):
    set_up_run(["hero"])
    computed = add_claim("hero", "FY27Q1", 15.0, source="computed")
    money = add_claim("hero", "FY27Q1", 4000.0, unit="crore")
    standalone = add_claim("hero", "FY27Q1", 15.0, basis="standalone")
    consolidated = add_claim("hero", "FY27Q2", 16.5, basis="consolidated")
    with db.get_session() as session:
        inputs = lead.company_inputs(session, ["hero"])

    picks = {"figures": [{"claim": computed, "input": "volume"}, {"claim": money, "input": "volume"},
                         {"claim": standalone, "input": "volume"}, {"claim": consolidated, "input": "volume"}]}
    mixed = (f"Item 4: claim {consolidated} is consolidated but claim {standalone} (volume for hero in FY27Q1) is "
             "standalone; pick figures on one basis.")
    assert lead.figure_errors(picks, claims_by_id(), inputs, PERIODS) == [
        f"Item 1: claim {computed} is a calculation, not a figure reported in the filings.",
        f"Item 2: claim {money} is an amount in crore, not a volume figure.", mixed]


def test_a_maths_error_for_one_company_does_not_stop_the_lead(toolbox, monkeypatch):
    set_up_run(["hero"])

    def broken(*args):
        raise ValueError("bad year end")
    monkeypatch.setattr(compute, "type_b", broken)

    with db.get_session() as session:
        result = lead.type_b_result(session, session.get(Run, 1), "hero", [])
    assert result["problems"] == ["the volume x price maths stopped: bad year end"] and result["pairs"] == []
