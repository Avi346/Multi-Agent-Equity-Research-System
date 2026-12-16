import json

from sqlmodel import select

from equity_research import db, llm
from equity_research.db import Claim, Document, Page, Run
from eval import baselines, rag

HERO_CLAIM = {"company": "hero", "kind": "numeric", "statement": "Revenue was 14,687.43 crore",
              "metric_label": "revenue", "period": "FY27Q2", "basis": "standalone", "document_id": 1, "page": 1,
              "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def add_hero_documents(presentation_text: str) -> None:
    # with the shared fixture, hero has results FY27Q2 (doc 1) and a transcript FY27Q1 (doc 3)
    with db.get_session() as session:
        session.add(Document(id=4, company="hero", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="presentation", path="hero_q2_deck.pdf", num_pages=1))
        session.add(Page(document_id=4, page_number=1, text=presentation_text))
        session.add(Document(id=5, company="hero", sector="autos", fy_end="March", period="FY27Q1",
                             doc_type="results", path="hero_q1.pdf", num_pages=1))
        session.add(Page(document_id=5, page_number=1, text="Revenue from operations 12,000.00"))
        session.commit()


def document_ids(pages: list[dict]) -> list[int]:
    ids = []
    for page in pages:
        if page["document_id"] not in ids:
            ids.append(page["document_id"])
    return ids


def test_whole_documents_come_in_order_and_only_for_the_company_and_periods(toolbox):
    add_hero_documents("Volumes grew 10%")

    pages, dropped = rag.full_context_pages("hero", ["FY27Q1", "Q2 FY27", "FY27Q2"], 100_000)

    # results first, newest period first, then presentation, then transcript; tvsmotor's doc 2 never
    assert document_ids(pages) == [1, 5, 4, 3] and dropped == []


def test_a_document_that_does_not_fit_is_left_out_whole_and_named(toolbox):
    add_hero_documents("x" * 5000)

    pages, dropped = rag.full_context_pages("hero", ["FY27Q1", "FY27Q2"], 1000)

    # the presentation is too big; the smaller transcript after it still fits
    assert document_ids(pages) == [1, 5, 3] and dropped == ["presentation FY27Q2"]


def test_closed_book_figures_are_checked_like_claims(toolbox):
    reply = json.dumps([
        {"company": "hero", "metric_label": "net profit", "period": "Q2 FY27", "basis": "Consolidated",
         "value": "1,203.50", "unit": "crore"},
        {"company": "hero", "metric_label": "one-off items", "period": "FY27Q2", "basis": "consolidated",
         "not_known": True},
        {"company": "maruti", "metric_label": "net profit", "period": "FY27Q2", "value": 1, "unit": "crore"},
        {"company": "hero", "metric_label": "net profit", "period": "FY27Q1", "value": True, "unit": "crore"},
        {"company": "hero", "metric_label": "net profit", "period": "FY27Q1", "value": 980},
        {"company": "hero", "metric_label": "net profit", "period": "FY27Q1", "value": "nan", "unit": "crore"},
        {"company": "hero", "metric_label": "net profit", "period": "sometime", "value": 1, "unit": "crore"},
        "net profit was high",
    ])

    claims, problems = baselines.parse_closed_book("Here you go:\n" + reply, ["hero"], run_id=1)
    infinite = baselines.parse_closed_book('[{"company": "hero", "metric_label": "x", "period": "FY27Q2", '
                                           '"value": Infinity, "unit": "crore"}]', ["hero"], 1)

    assert len(claims) == 2 and len(problems) == 6
    assert claims[0].kind == "numeric" and claims[0].value == 1203.5 and claims[0].period == "FY27Q2"
    assert claims[0].basis == "consolidated" and claims[0].source == "closed_book"
    assert claims[1].kind == "not_disclosed" and claims[1].value is None
    assert infinite[0] == []
    assert baselines.parse_closed_book("I don't know.", ["hero"], 1) == ([], ["the reply has no JSON list"])
    assert baselines.parse_closed_book('[{"a": 1,]', ["hero"], 1) == ([], ["the reply is not valid JSON"])


def test_a_closed_book_run_saves_unsourced_figures_and_a_report(toolbox, project_dir, monkeypatch):
    called = []
    reply = json.dumps([
        {"company": "hero", "metric_label": "net profit", "period": "FY27Q2", "basis": "consolidated",
         "value": 1203.5, "unit": "crore"},
        {"company": "hero", "metric_label": "one-off items", "period": "FY27Q2", "not_known": True},
    ])

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        called.append({"agent": agent, "tools": kwargs.get("tools"), "prompt": messages[0]["content"]})
        return {"content": reply}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = baselines.run_baseline("closed_book", "What was net profit?", ["hero"], ["FY27Q2"], 24, "A")

    assert len(called) == 1 and called[0]["agent"] == "closed_book" and called[0]["tools"] is None
    assert "Revenue from operations" not in called[0]["prompt"] and "# Guides" in called[0]["prompt"]
    assert result["figures"] == 1 and result["not_known"] == 1
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        claims = session.exec(select(Claim).where(Claim.run_id == run.id)).all()
        for claim in claims:
            assert claim.status == "unsourced" and claim.document_id is None and claim.quote is None
        assert run.status == "done" and run.config["system"] == "closed_book" and not run.config["verify"]
        assert "| hero | one-off items | FY27Q2 | None | not known |" in run.report


def test_a_full_context_run_gets_every_page_and_is_verified(toolbox, project_dir, monkeypatch):
    add_hero_documents("Volumes grew 10%")
    replies = {
        "full_context": [
            {"content": "", "tool_calls": [tool_call("a", "write_claim", HERO_CLAIM)]},
            {"content": "", "tool_calls": [tool_call("b", "finish", {"summary": "See claim 1."})]},
        ],
        "verifier:hero": [
            {"content": "", "tool_calls": [tool_call("v1", "answer", {
                "question": 1, "found": True, "value": 14687.43, "unit": "crore", "document_id": 1,
                "page": 1, "quote": "Revenue from operations 14,687.43"})]},
            {"content": "", "tool_calls": [tool_call("v2", "finish", {"summary": "Answered."})]},
        ],
        "lead": [{"content": "Revenue was 14,687.43 crore [claim 1]."}],
    }
    seen = {}

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        seen.setdefault(agent, []).append(messages)
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = baselines.run_baseline("full_context", "What was revenue?", ["hero"], ["FY27Q1", "FY27Q2"], 24)

    prompt = seen["full_context"][0][0]["content"]
    assert "documents for these periods, in full" in prompt and "Volumes grew 10%" in prompt
    assert "associate gain" in prompt and "12,000.00" in prompt and "secret tvs" not in prompt
    assert "rag_queries" not in seen and result["finished"]
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        claim = session.exec(select(Claim).where(Claim.run_id == run.id)).one()
        assert claim.status == "verified" and claim.found_with == "full_context"
        assert run.config["dropped"] == {"hero": []} and run.status == "done" and run.report
