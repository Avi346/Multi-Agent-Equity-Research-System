import json

from sqlmodel import select

from equity_research import db, graph, llm, report
from equity_research.agents import parse_plan, supervisor_review, validate_review
from equity_research.db import Claim, Run
from equity_research.graph import clear_company, run_research

# round 1 gets three quarters of the total, so a total of 26 lets a 20-call plan through
TOTAL = 26
TASK = {"goal": "Find revenue for FY27Q2.", "claim_kinds": ["numeric"], "documents": ["results"]}
PLAN = {"companies": {"hero": {"budget": 10, "tasks": [TASK]}, "tvsmotor": {"budget": 10, "tasks": [TASK]}}}
AVAILABLE = {"hero": {"results": ["FY27Q2"], "transcript": ["FY27Q1"]}, "tvsmotor": {"results": ["FY27Q2"]}}
REVENUE = {"kind": "numeric", "statement": "Revenue was 14,687.43 crore", "metric_label": "revenue",
           "period": "FY27Q2", "basis": "standalone", "document_id": 1, "page": 1,
           "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}
ONE_OFF = {"kind": "quote", "statement": "Management called the associate gain a one-off",
           "metric_label": "associate gain", "period": "FY27Q1", "document_id": 3, "page": 1,
           "quote": "Management called the associate gain a one-off."}
CONCLUSION = {"content": "Management called the associate gain a one-off [claim 2]."}
NOTHING_FOUND = {"content": "The filings gave no findings for this question."}
FOLLOW_UP_TASK = {"goal": "Find how management described the associate gain in the FY27Q1 call.",
                  "claim_kinds": ["quote"], "documents": ["transcript"], "lead": 1}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def reply(call_id, name, arguments):
    return {"content": "", "tool_calls": [tool_call(call_id, name, arguments)]}


def finish_reply():
    return reply("f", "finish", {"summary": "Done, see the claims."})


def decision(kind, reason, companies=None):
    answer = {"decision": kind, "reason": reason}
    if companies is not None:
        answer["companies"] = companies
    return {"content": json.dumps(answer)}


def fake_agents(replies, seen):
    def call(provider, model, messages, tools=None, agent=None, **kwargs):
        seen.setdefault(agent, []).append(messages)
        return replies[agent].pop(0)
    return call


def run_row(run_id):
    with db.get_session() as session:
        return session.get(Run, run_id)


def test_a_follow_up_round_recovers_a_missed_fact(toolbox, project_dir, monkeypatch):
    follow_up = {"hero": {"budget": 5, "tasks": [FOLLOW_UP_TASK]}}
    replies = {
        "supervisor": [{"content": json.dumps(PLAN)}],
        "investigator:hero": [
            reply("h1", "write_claim", REVENUE),
            reply("h2", "add_lead", {"description": "The quarter had an associate gain.",
                                     "where_to_look": "the FY27Q1 transcript"}),
            finish_reply(),
            # round 2
            reply("h3", "write_claim", ONE_OFF),
            finish_reply(),
        ],
        "investigator:tvsmotor": [finish_reply()],
        "supervisor_review": [decision("follow_up", "The one-off is not explained yet.", follow_up),
                              decision("finish", "The one-off is now explained.")],
        "lead": [CONCLUSION],
    }
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, seen))

    result = run_research("Which one-offs changed profit?", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)

    # the review saw the claim and the lead, and how many calls were left: 26 minus hero's two calls
    review_prompt = seen["supervisor_review"][0][0]["content"]
    assert "Revenue was 14,687.43 crore [FY27Q2, standalone]" in review_prompt
    assert "- lead 1: The quarter had an associate gain. Look in: the FY27Q1 transcript" in review_prompt
    assert "Tool calls left: 24" in review_prompt
    # only hero went out again, with the follow-up task, and its claim is marked round 2
    assert len(seen["investigator:tvsmotor"]) == 1
    assert "1. Find how management described the associate gain" in seen["investigator:hero"][3][0]["content"]
    with db.get_session() as session:
        rounds = []
        for claim in session.exec(select(Claim).order_by(Claim.id)).all():
            rounds.append((claim.kind, claim.round))
    assert rounds == [("numeric", 1), ("quote", 2)]
    run = run_row(result["run_id"])
    assert run.status == "done"
    first, second = run.rounds
    assert (first["decision"], first["budget_left"], first["leads_followed"]) == ("follow_up", 24, [1])
    assert first["follow_up"] == follow_up and first["calls_used"] == {"hero": 2, "tvsmotor": 0}
    assert (second["round"], second["decision"], second["reason"]) == (2, "finish", "The one-off is now explained.")
    assert (run.leads[0]["status"], run.leads[0]["followed_in_round"]) == ("followed", 2)
    assert result["results"][1]["trace_path"].endswith("run_2_hero_round2.json")


def test_follow_up_plans_are_checked():
    leads = [{"company": "hero", "status": "open"}, {"company": "tvsmotor", "status": "open"},
             {"company": "hero", "status": "followed"}]
    good = {"decision": "follow_up", "reason": "Missing one-off.",
            "companies": {"hero": {"budget": 5, "tasks": [FOLLOW_UP_TASK]}}}
    assert validate_review(good, AVAILABLE, 10, leads) == []
    assert validate_review({"decision": "finish", "reason": "All verified."}, AVAILABLE, 10, leads) == []

    assert validate_review(good, AVAILABLE, 4, leads) == ["The budgets add up to 5, but only 4 calls are left."]
    assert validate_review({"decision": "stop"}, AVAILABLE, 10, leads)[0].startswith("The reply must be JSON")
    assert validate_review({"decision": "finish", "reason": " "}, AVAILABLE, 10, leads) == ["Give a reason for the decision."]
    no_companies = {"decision": "follow_up", "reason": "r", "companies": {}}
    assert "at least one company" in validate_review(no_companies, AVAILABLE, 10, leads)[0]
    maruti = {"decision": "follow_up", "reason": "r", "companies": {"maruti": good["companies"]["hero"]}}
    assert validate_review(maruti, AVAILABLE, 10, leads) == ["'maruti' is not one of the companies in this run."]
    for lead, message in [(2, "which belongs to tvsmotor"), (3, "which was already followed"),
                          (9, "which does not exist")]:
        task = dict(FOLLOW_UP_TASK, lead=lead)
        plan = {"decision": "follow_up", "reason": "r", "companies": {"hero": {"budget": 5, "tasks": [task]}}}
        assert message in validate_review(plan, AVAILABLE, 10, leads)[0]
    # the round-1 checks still apply: no figures in goals, documents the company has
    task = dict(FOLLOW_UP_TASK, goal="Confirm the gain of 397 crore.", documents=["annual_report"])
    plan = {"decision": "follow_up", "reason": "r", "companies": {"hero": {"budget": 5, "tasks": [task]}}}
    assert len(validate_review(plan, AVAILABLE, 10, leads)) == 2


def test_a_reply_that_lacks_only_its_last_brace_is_still_read():
    review = {"decision": "follow_up", "reason": "Missing one-off.",
              "companies": {"hero": {"budget": 5, "tasks": [FOLLOW_UP_TASK]}}}
    text = json.dumps(review)
    assert parse_plan(text[:-1]) == review
    assert parse_plan("```json\n" + text[:-1] + "\n```") == review
    # a reply that was cut off lacks more than one
    assert parse_plan(text[:-2]) is None and parse_plan(text[:-5]) is None


def test_the_round_limit_is_kept_by_code(toolbox, project_dir, monkeypatch):
    again = {"hero": {"budget": 5, "tasks": [TASK]}}
    replies = {
        "supervisor": [{"content": json.dumps(PLAN)}],
        "investigator:hero": [finish_reply(), finish_reply(), finish_reply()],
        "investigator:tvsmotor": [finish_reply()],
        # the supervisor would go on for ever; code stops it after two follow-up rounds
        "supervisor_review": [decision("follow_up", "More.", again), decision("follow_up", "More.", again)],
        "lead": [NOTHING_FOUND],
    }
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, seen))

    result = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)

    run = run_row(result["run_id"])
    assert len(seen["supervisor_review"]) == 2 and len(seen["investigator:hero"]) == 3
    assert len(run.rounds) == 3 and run.rounds[2]["reason"] == "no follow-up rounds left"
    assert run.status == "done"


def test_a_rejected_review_ends_the_run_instead_of_failing_it(toolbox, project_dir, monkeypatch):
    replies = {"supervisor": [{"content": json.dumps(PLAN)}],
               "investigator:hero": [finish_reply()], "investigator:tvsmotor": [finish_reply()],
               "supervisor_review": [{"content": "I think we are done."}, {"content": "Still done."}],
               "lead": [NOTHING_FOUND]}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, {}))

    result = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)

    run = run_row(result["run_id"])
    assert run.status == "done" and run.rounds[0]["reason"].startswith("review rejected: The reply must be JSON")


def save_vehicles(status, question_type="B"):
    # both quarters of hero have a figure for the vehicles sold; the second one has the given status
    with db.get_session() as session:
        run = session.get(Run, 1)
        run.periods = ["FY27Q1", "FY27Q2"]
        run.config = {"question_type": question_type}
        session.add(run)
        for period, given in [("FY27Q1", "verified"), ("FY27Q2", status)]:
            session.add(Claim(run_id=1, company="hero", kind="numeric", statement="s", metric_label="Vehicles sold",
                              period=period, status=given))
        session.commit()


def review_hero(monkeypatch, replies):
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents({"supervisor_review": replies}, seen))
    review = supervisor_review("q", ["hero"], ["FY27Q1", "FY27Q2"], 1, "summary", 10, 2, "B")
    return review, seen["supervisor_review"]


def test_the_supervisor_cannot_finish_while_a_needed_figure_is_not_verified(toolbox, monkeypatch):
    save_vehicles("unconfirmed")
    follow_up = {"hero": {"budget": 5, "tasks": [TASK]}}
    review, asked = review_hero(monkeypatch, [decision("finish", "All verified."),
                                              decision("follow_up", "Look again.", follow_up)])
    assert review["decision"] == "follow_up" and len(asked) == 2
    refusal = asked[1][-1]["content"]
    assert "You cannot finish yet" in refusal and "hero FY27Q2: vehicles sold" in refusal
    assert "hero FY27Q1" not in refusal
    # it is held back once; if it insists, the run goes on to the lead
    review, asked = review_hero(monkeypatch, [decision("finish", "Done."), decision("finish", "Done.")])
    assert review["decision"] == "finish" and review["reason"].startswith("review rejected: You cannot finish yet")


def test_the_supervisor_can_finish_when_every_needed_figure_is_verified(toolbox, monkeypatch):
    save_vehicles("verified")
    review, asked = review_hero(monkeypatch, [decision("finish", "All verified.")])
    assert review == {"decision": "finish", "reason": "All verified."} and len(asked) == 1


def test_other_questions_leave_the_decision_to_the_supervisor(toolbox, monkeypatch):
    save_vehicles("unconfirmed", question_type="A")
    review, asked = review_hero(monkeypatch, [decision("finish", "Nothing more to find.")])
    assert review["decision"] == "finish" and len(asked) == 1


def test_no_review_is_asked_when_too_few_calls_are_left(monkeypatch):
    def no_call(*args, **kwargs):
        raise AssertionError("the supervisor should not be asked")
    monkeypatch.setattr(llm, "call_llm", no_call)

    review = graph.decide({"round": 1}, budget_left=4)

    assert review == {"decision": "finish", "reason": "only 4 tool calls left"}


def test_running_a_round_again_keeps_the_earlier_rounds(toolbox):
    with db.get_session() as session:
        for round_number in [1, 2]:
            session.add(Claim(run_id=1, company="hero", round=round_number, kind="numeric", statement="s"))
        session.add(Claim(run_id=1, company="tvsmotor", round=2, kind="numeric", statement="s"))
        run = session.get(Run, 1)
        run.leads = [{"company": "hero", "round": 1, "status": "open"},
                     {"company": "hero", "round": 2, "status": "open"}]
        session.add(run)
        session.commit()

    clear_company(1, "hero", 2)

    with db.get_session() as session:
        left = []
        for claim in session.exec(select(Claim).order_by(Claim.id)).all():
            left.append((claim.company, claim.round))
        assert left == [("hero", 1), ("tvsmotor", 2)]
        assert session.get(Run, 1).leads == [{"company": "hero", "round": 1, "status": "open"}]


def test_an_error_made_up_for_in_a_later_round_no_longer_counts():
    hero_error = {"company": "hero", "round": 1, "stage": "investigator", "error": "InternalServerError"}
    tvs_error = {"company": "tvsmotor", "round": 1, "stage": "verifier", "error": "InternalServerError"}
    rounds = [{"round": 1, "calls_used": {"hero": 1, "tvsmotor": 9}}, {"round": 2, "calls_used": {"hero": 10}}]
    run = Run(question="q", rounds=rounds, incomplete=[hero_error, tvs_error])

    # hero ran again cleanly in round 2; tvsmotor was never sent again
    assert report.unresolved_errors(run) == [tvs_error]

    hero_again = {"company": "hero", "round": 2, "stage": "investigator", "error": "InternalServerError"}
    run = Run(question="q", rounds=rounds, incomplete=[hero_error, hero_again])
    assert report.unresolved_errors(run) == [hero_error, hero_again]
