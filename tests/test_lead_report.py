import json

import httpx
import openai

from equity_research import config, db, lead, llm, report
from equity_research.db import Claim, Run, XbrlFact, now_text

PERIODS = ["FY26Q2", "FY27Q2"]
BASES = {"hero": "consolidated"}
QUOTE = "Revenue from operations 14,687.43"


def add_claim(statement, value, status="verified", unit="crore", period="FY27Q2", basis="consolidated"):
    with db.get_session() as session:
        claim = Claim(run_id=1, company="hero", kind="numeric", statement=statement, metric_label=statement,
                      value=value, unit=unit, period=period, basis=basis, document_id=1, page=1, quote=QUOTE,
                      precision=2, status=status)
        session.add(claim)
        session.commit()
        return claim.id


def set_up_run():
    gain = add_claim("Exceptional gain", 30.0)
    add_claim("Revenue", 14687.43)
    disputed = add_claim("Other income", 50.0, status="disputed")
    margin = add_claim("Margin", 12.5, unit="%")
    standalone = add_claim("Standalone gain", 8.0, basis="standalone")
    old = add_claim("Old gain", 4.0, period="FY25Q4")
    computed = add_claim("Profit change without the gain", 20.0)
    with db.get_session() as session:
        claim = session.get(Claim, computed)
        claim.source = "computed"
        claim.code = "# inputs: {}\nresult = 0"
        session.add(claim)
        session.commit()
    with db.get_session() as session:
        run = session.get(Run, 1)
        run.question = "How much of the profit change came from one-offs?"
        run.companies = ["hero"]
        run.periods = PERIODS
        run.config = {"verify": True}
        session.add(run)
        for period, value in [("FY26Q2", 100.0), ("FY27Q2", 150.0)]:
            session.add(XbrlFact(company="hero", period=period, basis="consolidated", metric="net_profit",
                                 value_crore=value))
        session.commit()
    return {"gain": gain, "disputed": disputed, "margin": margin, "standalone": standalone, "old": old,
            "computed": computed}


def usable_by_id():
    with db.get_session() as session:
        claims = lead.usable_claims(session, session.get(Run, 1))
    by_id = {}
    for claim in claims:
        by_id[claim.id] = claim
    return by_id


def fake_lead(replies, seen):
    def call(provider, model, messages, agent=None, **kwargs):
        seen.append(messages)
        return {"content": replies.pop(0)}
    return call


def pick(*items):
    return json.dumps({"one_offs": list(items)})


def test_the_one_off_pick_is_checked_by_code(toolbox):
    ids = set_up_run()
    by_id = usable_by_id()

    assert lead.pick_errors({"one_offs": [{"claim": ids["gain"], "effect": "gain", "line": "other"}]}, by_id, BASES, PERIODS) == []
    picks = {"one_offs": [{"claim": ids["disputed"], "effect": "gain", "line": "other"},
                          {"claim": ids["margin"], "effect": "gain", "line": "other"},
                          {"claim": ids["standalone"], "effect": "gain", "line": "other"},
                          {"claim": ids["old"], "effect": "rise", "line": "other"},
                          {"claim": ids["gain"], "effect": "gain", "line": "other"},
                          {"claim": ids["gain"], "effect": "loss", "line": "other"},
                          {"claim": ids["computed"], "effect": "gain", "line": "other"}]}
    assert lead.pick_errors(picks, by_id, BASES, PERIODS) == [
        f"Item 1: claim {ids['disputed']} is not one of the findings listed.",
        f"Item 2: claim {ids['margin']} is not an amount in crore.",
        f"Item 3: claim {ids['standalone']} is standalone, but hero's net profit is consolidated.",
        'Item 4: effect must be "gain" or "loss".',
        f"Item 4: claim {ids['old']} is for FY25Q4, not one of the periods asked about.",
        f"Item 6: claim {ids['gain']} is picked twice.",
        f"Item 7: claim {ids['computed']} is a calculation, not an item reported in the filings."]
    assert lead.pick_errors(None, by_id, BASES, PERIODS) == ['The reply must be JSON with a "one_offs" list (it may be empty).']


def test_one_item_found_twice_cannot_be_picked_twice(toolbox):
    ids = set_up_run()
    note = add_claim("Exceptional gain explained in the note", -30.0)
    by_id = usable_by_id()

    picks = {"one_offs": [{"claim": ids["gain"], "effect": "gain", "line": "other"}, {"claim": note, "effect": "gain", "line": "other"}]}
    expected = (f"Item 2: claims {ids['gain']} and {note} are both 30.0 crore for hero in FY27Q2, so they are "
                "the same item; pick it once.")
    assert lead.pick_errors(picks, by_id, BASES, PERIODS) == [expected]


def test_the_lead_gets_one_rewrite_then_bad_numbers_are_removed(toolbox, project_dir, monkeypatch):
    ids = set_up_run()
    gain, disputed = ids["gain"], ids["disputed"]
    replies = ["```json\n" + pick({"claim": gain, "effect": "gain", "line": "other"}) + "\n```",
               f"Net profit rose 50 crore; one-offs explain 60% of it [claim {gain}], about 45% [claim {disputed}].",
               f"Net profit rose 50 crore; one-offs explain 60% of it [claim {gain}], with 45 crore left [claim {disputed}]."]
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_lead(replies, seen))

    result = lead.run_lead(1, "A")

    pair = result["results"][0]["pairs"][0]
    assert (pair["profit_change"], pair["one_off_change"], pair["one_off_share"]) == (50.0, 30.0, 60.0)
    first_prompt = seen[1][0]["content"]
    assert "share of the profit change from one-offs 60.0 %" in first_prompt
    assert "hero: Other income for FY27Q2 is disputed (no figure)." in first_prompt
    assert f"claim {disputed} (" not in first_prompt
    feedback = seen[2][-1]["content"]
    assert "45 is not in the findings or the calculations." in feedback
    assert f"claim {disputed} is not one of the findings listed." in feedback
    assert result["conclusion"] == (f"Net profit rose 50 crore; one-offs explain 60% of it [claim {gain}], "
                                    "with [number removed] crore left [citation removed].")
    assert (result["removed_numbers"], result["removed_citations"]) == (["45"], [disputed])
    with db.get_session() as session:
        assert session.get(Run, 1).lead == result


def test_a_pick_rejected_twice_gives_no_shares(toolbox, project_dir, monkeypatch):
    ids = set_up_run()
    replies = ["Claim 1 looks like a one-off.", pick({"claim": ids["margin"], "effect": "gain", "line": "other"}),
               "No figures were settled."]
    monkeypatch.setattr(llm, "call_llm", fake_lead(replies, []))

    result = lead.run_lead(1, "A")
    report.make_report(1)

    assert result["results"] == [] and result["pick_errors"] == [f"Item 1: claim {ids['margin']} is not an amount in crore."]
    with db.get_session() as session:
        run = session.get(Run, 1)
    assert "The lead's pick of one-offs was rejected, so none were used" in run.report
    assert run.report_data["pick_errors"] == result["pick_errors"]


def log_line(model, agent, prompt_tokens, completion_tokens, seconds, waited, run_id="1", time=None):
    if time is None:
        time = now_text()
    return {"time": time, "provider": "nvidia", "model": model, "run_id": run_id, "agent": agent,
            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "seconds": seconds,
            "seconds_rate_limited": waited, "cache_hit": False}


def write_log(lines):
    text = ""
    for line in lines:
        text += json.dumps(line) + "\n"
    config.LLM_LOG.write_text(text, encoding="utf-8")


def test_metrics_count_only_this_run(toolbox):
    write_log([log_line("moonshotai/kimi-k3.1-pro", "investigator:hero", 1000, 100, 5.0, 2.0),
               log_line("mistralai/mistral-large-4-1t-a52b", "verifier:hero", 2000, 0, 3.0, 0.0),
               log_line("other/model", "lead", 10, 10, 1.0, 0.0),
               # the same run id from an earlier, deleted run, and another run
               log_line("moonshotai/kimi-k3.1-pro", "supervisor", 9999, 9999, 99.0, 0.0, time="2000-01-01 00:00:00"),
               log_line("moonshotai/kimi-k3.1-pro", "supervisor", 9999, 9999, 99.0, 0.0, run_id="2")])

    report.save_metrics(1, 12.44)
    report.save_metrics(1, 1.0)

    with db.get_session() as session:
        run = session.get(Run, 1)
    # Kimi: 1,000 x $2 + 100 x $10 per million = $0.003; Mistral: 2,000 x $0.70 per million = $0.0014
    assert (run.tokens, run.cost_inr, run.seconds_rate_limited) == (3120, round(0.0044 * 92.9, 2), 2.0)
    assert run.seconds_by_stage == {"investigate": 5.0, "verify": 3.0, "lead": 1.0}
    # a resumed run adds the clock time of each sitting
    assert run.seconds_total == 13.4
    assert report.run_metrics(run)["unpriced_models"] == ["other/model"]


def test_the_report_lists_findings_disputes_errors_and_the_footer(toolbox, project_dir, monkeypatch):
    ids = set_up_run()
    replies = [pick({"claim": ids["gain"], "effect": "gain", "line": "other"}), f"Net profit rose 50 crore [claim {ids['gain']}]."]
    monkeypatch.setattr(llm, "call_llm", fake_lead(replies, []))
    lead.run_lead(1, "A")
    with db.get_session() as session:
        run = session.get(Run, 1)
        run.rounds = [{"round": 1, "calls_used": {"hero": 9}, "decision": "finish", "reason": "All found."}]
        run.incomplete = [{"company": "hero", "round": 1, "stage": "verifier", "error": "InternalServerError"}]
        session.add(run)
        session.commit()
    write_log([log_line("moonshotai/kimi-k3.1-pro", "lead", 1000, 100, 5.0, 0.0)])
    report.save_metrics(1, 61.2)

    report.make_report(1)

    with db.get_session() as session:
        run = session.get(Run, 1)
    text = run.report
    assert f"## Conclusion\n\nNet profit rose 50 crore [claim {ids['gain']}]." in text
    assert "| hero | consolidated | FY26Q2 to FY27Q2 | 100.00 to 150.00 | +50.00 | 0.00 to 30.00 | +30.00 | +20.00 | +60.00% |" in text
    assert f"One-offs used: claim {ids['gain']} (gain)." in text
    assert (f'- [claim {ids["gain"]}] Exceptional gain: **30.00 crore** (FY27Q2, consolidated). '
            f'[results FY27Q2, page 1](<hero.pdf#page=1>): "{QUOTE}"') in text
    assert "## Disputed (not used in the conclusion)\n\n" in text and f"[claim {ids['disputed']}] hero: Other income" in text
    assert "Stopped by an error: hero verifier" in text
    assert "- Round 1: tool calls used: hero 9. Then finish: All found." in text
    assert text.endswith("Took 61 s · ₹0.28 · 6 claims verified")
    assert run.report_data["verified"] == 6 and len(run.report_data["findings"]) == 6
    assert run.report_data["findings"][0]["document"] == {"path": "hero.pdf", "doc_type": "results", "period": "FY27Q2"}


def test_a_provider_error_leaves_a_report_without_a_conclusion(toolbox, project_dir, monkeypatch):
    set_up_run()

    def busy(*args, **kwargs):
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(llm, "call_llm", busy)

    result = lead.run_lead(1, None)
    report.make_report(1)

    assert result["error"].startswith("APIConnectionError")
    with db.get_session() as session:
        run = session.get(Run, 1)
    assert "No conclusion: the lead stopped with an error (APIConnectionError" in run.report
    assert run.report_data["lead_error"] == result["error"]


def test_a_zero_change_has_no_minus_sign():
    assert report.change_text(-0.0, "%") == "+0.00%"


def test_a_total_and_its_items_cannot_both_be_picked(toolbox):
    set_up_run()
    impairment = add_claim("Impairment of power plants (exceptional item)", 177.0)
    labour = add_claim("Labour codes impact (exceptional item)", 5.0)
    total = add_claim("Exceptional items", -182.0)
    by_id = usable_by_id()

    picks = {"one_offs": [{"claim": impairment, "effect": "loss", "line": "other"}, {"claim": labour, "effect": "loss", "line": "other"},
                          {"claim": total, "effect": "loss", "line": "other"}]}
    assert lead.pick_errors(picks, by_id, BASES, PERIODS) == [
        (f"Item 3: claim {total} (182.0 crore) equals the other items for hero in FY27Q2 added up, so it is their "
        "total; pick the items or the total, not both.")]
    # the items alone, or the total alone, are fine
    assert lead.pick_errors({"one_offs": picks["one_offs"][:2]}, by_id, BASES, PERIODS) == []
    assert lead.pick_errors({"one_offs": picks["one_offs"][2:]}, by_id, BASES, PERIODS) == []


def test_a_total_of_a_loss_and_a_gain_is_found(toolbox):
    set_up_run()
    provision = add_claim("Provision for disputed liabilities (exceptional item)", 43.23)
    sale = add_claim("Profit on sale of assets (exceptional item)", 29.98)
    total = add_claim("Exceptional items, net", 13.25)
    by_id = usable_by_id()

    picks = {"one_offs": [{"claim": provision, "effect": "loss", "line": "other"}, {"claim": sale, "effect": "gain", "line": "other"},
                          {"claim": total, "effect": "loss", "line": "other"}]}
    assert len(lead.pick_errors(picks, by_id, BASES, PERIODS)) == 1


def test_negative_precision_prints_whole_number():
    assert report.number_text(500.0, -2) == "500"
    assert report.number_text(12345.0, -2) == "12,300"
    assert report.number_text(14687.43, 2) == "14,687.43"


def test_the_lead_sees_each_findings_quote():
    claim = Claim(id=7, run_id=1, company="indiacem", kind="numeric", statement="Exceptional items were 6.01 crore",
                  metric_label="exceptional items", period="FY26Q2", basis="consolidated", value=6.01, unit="crore",
                  quote="| 6 | Exceptional Items-Expense/(Income) | - | 25.28 | 6.01 |")
    text = lead.findings_text([claim])
    assert '[quote: "| 6 | Exceptional Items-Expense/(Income) | - | 25.28 | 6.01 |"]' in text


def test_a_pick_that_leaves_out_an_exceptional_line_is_asked_again(toolbox, project_dir, monkeypatch):
    ids = set_up_run()
    earlier = add_claim("Exceptional items - loss/(gain) (net)", 12.0, period="FY26Q2")
    add_claim("Profit before exceptional items and tax", 500.0, period="FY26Q2")
    add_claim("Exceptional items", 7.0, period="FY26Q2", basis="standalone")
    by_id = usable_by_id()
    only_gain = {"one_offs": [{"claim": ids["gain"], "effect": "gain", "line": "other"}]}
    assert lead.pick_errors(only_gain, by_id, BASES, PERIODS) == []
    message = (f"Nothing was picked for hero in FY26Q2, but claim {earlier} (Exceptional items - loss/(gain) (net)) "
               "is an exceptional items line for that period. Pick it, or the items inside it.")
    assert lead.missed_line_errors(only_gain, by_id, BASES, PERIODS) == [message]

    seen = []
    replies = [pick({"claim": ids["gain"], "effect": "gain", "line": "other"}),
               pick({"claim": ids["gain"], "effect": "gain", "line": "other"}, {"claim": earlier, "effect": "loss", "line": "other"}), "Done."]
    monkeypatch.setattr(llm, "call_llm", fake_lead(replies, seen))
    result = lead.run_lead(1, "A")
    assert sorted(item["claim"] for item in result["one_offs"]) == sorted([ids["gain"], earlier])
    assert "Pick it, or the items inside it." in seen[1][-1]["content"]


def test_a_retry_that_is_worse_keeps_the_first_valid_pick(toolbox, project_dir, monkeypatch):
    ids = set_up_run()
    add_claim("Exceptional items", 12.0, period="FY26Q2")
    replies = [pick({"claim": ids["gain"], "effect": "gain", "line": "other"}), pick({"claim": ids["margin"], "effect": "gain", "line": "other"}),
               "Done."]
    monkeypatch.setattr(llm, "call_llm", fake_lead(replies, []))
    result = lead.run_lead(1, "A")
    assert [item["claim"] for item in result["one_offs"]] == [ids["gain"]]
    assert result["pick_errors"] == [] and result["results"][0]["pairs"]


def test_an_unconfirmed_finding_is_named_but_never_given_a_figure(toolbox, project_dir, monkeypatch):
    ids = set_up_run()
    add_claim("Exceptional gain on sale", 9.53, status="unconfirmed", period="FY26Q2")
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_lead([pick({"claim": ids["gain"], "effect": "gain", "line": "other"}), "Done."], seen))
    lead.run_lead(1, "A")
    report.make_report(1)
    assert ("hero: Exceptional gain on sale for FY26Q2 was found but the check could not confirm it, so it is left "
            "out (no figure).") in seen[1][0]["content"]
    with db.get_session() as session:
        text = session.get(Run, 1).report
    assert "## Found but not confirmed (not used in the conclusion)" in text
    assert "hero: Exceptional gain on sale (FY26Q2)" in text and "9.53" not in text
