import json
from pathlib import Path

import httpx
import openai

from equity_research import llm, router


def reply(route, question_type=None, metric=None, companies=None, periods=None, not_covered=None, basis=None):
    if companies is None:
        companies = []
    if periods is None:
        periods = []
    if not_covered is None:
        not_covered = []
    return json.dumps({"route": route, "type": question_type, "metric": metric, "basis": basis,
                       "companies": companies, "not_covered": not_covered, "periods": periods})


def fake_router(replies, seen):
    def call(provider, model, messages, agent=None, **kwargs):
        seen.append(messages)
        return {"content": replies.pop(0)}
    return call


def routed_with(monkeypatch, replies, picked_companies=None, picked_periods=None, question="question"):
    if picked_companies is None:
        picked_companies = []
    if picked_periods is None:
        picked_periods = []
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_router(replies, seen))
    return router.route(question, picked_companies, picked_periods), seen


def test_a_rejected_reply_gets_one_more_try(toolbox, project_dir, monkeypatch):
    good = reply("STRUCTURED", metric="revenue", companies=["Hero"], periods=["FY27Q2", "fy27q1"])
    routed, seen = routed_with(monkeypatch, ["Sure! It is structured.", good])
    assert routed["route"] == "STRUCTURED" and routed["problems"] == []
    assert routed["companies"] == ["hero"] and routed["periods"] == ["FY27Q1", "FY27Q2"]
    assert "The answer was rejected:\n- The reply was not a JSON object." in seen[1][-1]["content"]
    prompt = seen[0][0]["content"]
    assert "- hero: Hero MotoCorp (autos)" in prompt and "FY27Q1, FY27Q2" in prompt and "{periods}" not in prompt

    routed, seen = routed_with(monkeypatch, [reply("MAYBE"), reply("INVESTIGATE", question_type="C")])
    assert routed["route"] is None and len(seen) == 2
    assert routed["problems"] == ["the router's answer was rejected: type must be one of: A, B, free-form."]


def test_each_field_is_checked(toolbox, project_dir):
    companies = router.manifest_companies()
    assert router.reply_errors(None, companies) == ["The reply was not a JSON object."]
    assert router.reply_errors({"route": "OUT_OF_SCOPE", "companies": "junk"}, companies) == []
    errors = router.reply_errors({"route": "STRUCTURED", "metric": "ebitda", "companies": ["hero", "tata steel", 7],
                                  "periods": ["Q2 FY27"], "not_covered": "Tata", "basis": "group"}, companies)
    metrics = "revenue, net_profit, profit_before_tax, total_expenses, other_income, exceptional_items, tax"
    assert errors == ["companies must be a list of company ids.", "not_covered must be a list of names.",
                      "Q2 FY27 is not a period like FY27Q2 or FY26.", f"metric must be one of: {metrics}.",
                      "basis must be standalone, consolidated or null."]
    odd = {"route": "STRUCTURED", "metric": ["revenue"], "basis": ["standalone"], "type": {}, "periods": "FY27Q2"}
    assert router.reply_errors(odd, companies) == ["periods must be a list.", f"metric must be one of: {metrics}.",
                                                   "basis must be standalone, consolidated or null."]
    assert router.reply_errors({"route": ["INVESTIGATE"]}, companies) == [
        "route must be one of: STRUCTURED, INVESTIGATE, OUT_OF_SCOPE."]
    errors = router.reply_errors({"route": "INVESTIGATE", "type": "B", "companies": ["tata steel"]}, companies)
    wrong_id = "tata steel is not a company id from the list; put a company that is not in the list in not_covered."
    assert errors == [wrong_id]


def test_the_pickers_fill_gaps_but_never_add(toolbox, project_dir, monkeypatch):
    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="free-form")],
                            picked_companies=["Hero", "hero"], picked_periods=["fy27q2", "FY27Q1"])
    assert routed["companies"] == ["hero"] and routed["periods"] == ["FY27Q1", "FY27Q2"]
    assert routed["problems"] == [] and routed["question_type"] == "free-form"

    named = reply("INVESTIGATE", question_type="free-form", companies=["hero"], periods=["FY27Q2"])
    routed, _ = routed_with(monkeypatch, [named], picked_companies=["tvsmotor"], picked_periods=["FY27Q1"])
    assert routed["companies"] == ["hero"] and routed["periods"] == ["FY27Q2"]


def test_scope_and_data_problems_stop_the_question(toolbox, project_dir, monkeypatch):
    covered = reply("INVESTIGATE", question_type="A", companies=["hero"], periods=["FY27Q2", "FY27Q1"],
                    not_covered=["Tata Steel"])
    routed, _ = routed_with(monkeypatch, [covered])
    assert routed["problems"] == ["not in the data: Tata Steel"]

    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="B", companies=["hero"],
                                                periods=["FY27Q2"])])
    assert routed["periods"] == ["FY26Q2", "FY27Q2"] and routed["problems"] == ["no data for hero in FY26Q2"]
    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="B", periods=["FY27Q2"])],
                            picked_companies=["hero"], question="Hero's revenue growth quarter-on-quarter?")
    assert routed["periods"] == ["FY27Q1", "FY27Q2"] and routed["problems"] == []
    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="A", companies=["hero"])],
                            picked_periods=["Q2"])
    assert routed["problems"] == ["Q2 is not a period like FY27Q2 or FY26",
                                  "a question about a change needs two periods"]

    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="free-form")],
                            picked_companies=["acme"], picked_periods=["Q2"])
    assert routed["problems"] == ["acme is not a company in the data", "Q2 is not a period like FY27Q2 or FY26"]

    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="free-form")])
    assert routed["problems"] == ["no company was named in the question or picked",
                                  "no period was named in the question or picked"]

    six = ["hero", "tvsmotor", "maruti", "eicher", "mm", "tmpv"]
    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="free-form", companies=six,
                                                periods=["FY26Q3", "FY26Q4", "FY27Q1", "FY27Q2", "FY26"])])
    assert routed["problems"] == ["at most 5 companies can be investigated at once",
                                  "at most 4 periods can be investigated at once"]
    # a structured table costs nothing, so it has no limits (the data check still runs)
    routed, _ = routed_with(monkeypatch, [reply("STRUCTURED", metric="revenue", companies=six,
                                                periods=["FY26Q3", "FY26Q4", "FY27Q1", "FY27Q2", "FY26"])])
    assert routed["problems"][0] == "no data for hero in FY26Q3" and "at most" not in " ".join(routed["problems"])

    # a structured answer needs a checked XBRL figure; a full year has none, and tvsmotor has no XBRL here
    routed, _ = routed_with(monkeypatch, [reply("STRUCTURED", metric="revenue", companies=["hero", "tvsmotor"],
                                                periods=["FY27Q2", "FY26"])])
    assert routed["periods"] == ["FY26", "FY27Q2"]
    assert routed["problems"] == ["no data for hero in FY26", "no data for tvsmotor in FY26",
                                  "no data for tvsmotor in FY27Q2"]
    # an investigation only needs a document or a filed figure for the period
    routed, _ = routed_with(monkeypatch, [reply("INVESTIGATE", question_type="free-form",
                                                companies=["tvsmotor"], periods=["FY27Q1", "FY27Q2"])])
    assert routed["problems"] == ["no data for tvsmotor in FY27Q1"]


def test_each_route_ends_in_the_right_place(toolbox, project_dir, monkeypatch):
    runs = []

    def fake_run(question, companies, periods, total_budget, question_type=None):
        runs.append((question, companies, periods, total_budget, question_type))
        return {"run_id": 7}

    monkeypatch.setattr(router, "run_research", fake_run)
    replies = [reply("OUT_OF_SCOPE", companies=["hero"]),
               reply("STRUCTURED", metric="revenue", companies=["hero"], periods=["FY27Q2", "FY27Q1"],
                     basis="standalone"),
               reply("INVESTIGATE", question_type="free-form", companies=["hero"], periods=["FY27Q2"]),
               reply("INVESTIGATE", question_type="B", companies=["hero"], periods=["FY27Q2", "FY27Q1"]),
               reply("INVESTIGATE", question_type="A", companies=["hero"], periods=["FY27Q2", "FY25Q2"])]
    monkeypatch.setattr(llm, "call_llm", fake_router(replies, []))

    result = router.answer("Should I buy Hero?", [], [], 40)
    assert result["reply"] == router.OUT_OF_SCOPE_REPLY and result["run"] is None and result["table"] == ""
    result = router.answer("Hero revenue?", [], [], 40)
    assert "| hero | standalone | 12,000.00 | 14,687.43 | +22.4% |" in result["table"] and result["run"] is None
    result = router.answer("Why did Hero's margins move?", [], [], 40)
    assert result["run"] == {"run_id": 7}
    router.answer("Volume or price?", [], [], 30)
    result = router.answer("One-offs in Hero's profit change?", [], [], 30)
    assert result["reply"] == "The question was not run: no data for hero in FY25Q2."
    assert runs == [("Why did Hero's margins move?", ["hero"], ["FY27Q2"], 40, None),
                    ("Volume or price?", ["hero"], ["FY27Q1", "FY27Q2"], 30, "B")]


def test_a_router_outage_runs_nothing(toolbox, project_dir, monkeypatch):
    def down(provider, model, messages, agent=None, **kwargs):
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://example.test"))

    monkeypatch.setattr(llm, "call_llm", down)
    result = router.answer("Why did Hero's margins move?", [], [], 40)
    assert result == {"routing": None, "reply": "The router could not be reached (APIConnectionError), so nothing "
                                                 "was run.", "table": "", "run": None}


def always(session, route, company, period, metric):
    return True


def test_ten_questions_route_correctly_with_recorded_replies(toolbox, project_dir, monkeypatch):
    # replies recorded once from the live router (scripts/record_router_replies.py); the data checks are tested
    # above, and the test database does not hold the dev companies' filings
    monkeypatch.setattr(router, "has_data", always)
    cases = json.loads((Path(__file__).parent / "router_questions.json").read_text(encoding="utf-8"))
    assert len(cases) == 10
    for case in cases:
        replies = list(case["replies"])
        monkeypatch.setattr(llm, "call_llm", fake_router(replies, []))
        routed = router.route(case["question"], case["picked_companies"], case["picked_periods"])
        got = {"route": routed["route"], "question_type": routed["question_type"], "metric": routed["metric"],
               "companies": routed["companies"], "periods": routed["periods"]}
        assert (got, routed["problems"], replies) == (case["expected"], [], []), case["question"]


def test_code_adds_the_period_a_change_is_compared_with():
    assert router.compared_period("Growth in FY27Q2?", "FY27Q2") == "FY26Q2"
    assert router.compared_period("Sequential growth in FY27Q1?", "FY27Q1") == "FY26Q4"
    assert router.compared_period("growth over the previous quarter", "FY27Q2") == "FY27Q1"
    assert router.compared_period("QoQ growth", "FY27Q2") == "FY27Q1"
    assert router.compared_period("Growth in FY27?", "FY27") == "FY26"
    # "quarterly" is not quarter on quarter
    assert router.compared_period("Quarterly growth in FY27Q2", "FY27Q2") == "FY26Q2"


def test_an_empty_or_huge_question_never_reaches_the_llm(toolbox, project_dir, monkeypatch):
    routed, seen = routed_with(monkeypatch, [], question="   ")
    assert routed["problems"] == ["the question is empty"] and seen == []
    routed, seen = routed_with(monkeypatch, [], question="x" * 1001)
    assert routed["problems"] == ["the question is longer than 1000 characters"] and seen == []
