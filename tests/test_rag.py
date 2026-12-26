import json

from sqlmodel import select

from equity_research import db, llm
from equity_research.db import Claim, Document, Run
from eval import baselines, rag

HERO_CLAIM = {"company": "hero", "kind": "numeric", "statement": "Revenue was 14,687.43 crore",
              "metric_label": "revenue", "period": "FY27Q2", "basis": "standalone", "document_id": 1, "page": 1,
              "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def fake_models():
    # every text gets the same vector, and the reranker prefers texts with more digits
    def embed(texts):
        vectors = []
        for text in texts:
            vectors.append([1.0, 0.0])
        return vectors

    def rerank(query, texts):
        scores = []
        for text in texts:
            digits = 0
            for character in text:
                if character.isdigit():
                    digits += 1
            scores.append(float(digits))
        return scores
    return {"embed": embed, "rerank": rerank}


def test_queries_are_used_only_when_they_are_a_list_of_short_texts():
    question = "What drove revenue?"

    assert rag.parse_queries('```json\n["revenue growth", "sales volume"]\n```', question) == \
        ["revenue growth", "sales volume"]
    assert rag.parse_queries('["a", "b", "a", "c", "d", "e"]', question) == ["a", "b", "c", "d"]
    assert rag.parse_queries('{"queries": "revenue"}', question) == [question]
    assert rag.parse_queries('["revenue", 5]', question) == [question]
    assert rag.parse_queries('["' + "x" * 300 + '"]', question) == [question]
    assert rag.parse_queries("[]", question) == [question]
    assert rag.parse_queries("no list here", question) == [question]
    assert rag.parse_queries(None, question) == [question]


def test_fusion_prefers_a_chunk_high_in_both_rankings():
    # chunks 1 and 2 are in both rankings, so they beat 0 and 3, each first in only one;
    # 0 and 3 tie, and on a tie the earlier chunk wins
    assert rag.fuse([[0, 1, 2], [3, 1, 2]]) == [1, 2, 0, 3]


def test_long_pages_are_split_into_overlapping_chunks():
    pages = [{"text": "a" * 3000}, {"text": "short page"}]

    chunks = rag.make_chunks(pages)

    owners = []
    for chunk in chunks:
        owners.append(chunk["page"])
    assert owners == [0, 0, 0, 1]
    assert len(chunks[0]["text"]) == rag.CHUNK_CHARS and chunks[3]["text"] == "short page"


def test_retrieval_keeps_the_best_distinct_pages_in_reranker_order():
    pages = []
    for number in range(12):
        pages.append({"text": f"revenue table {'9' * number}", "page": number})

    found = rag.retrieve(pages, ["revenue"], fake_models())

    numbers = []
    for page in found:
        numbers.append(page["page"])
    assert numbers == [11, 10, 9, 8, 7, 6, 5, 4]


def test_retrieval_never_leaves_the_company_or_the_period(toolbox, monkeypatch):
    monkeypatch.setattr(rag, "load_models", fake_models)

    pages = rag.retrieve_for_company("hero", ["Q2 FY27", "FY27Q2"], ["revenue secret tvs one-off"])

    # tvsmotor's page and hero's FY27Q1 transcript both match the query, but neither may come back
    assert len(pages) == 1 and pages[0]["document_id"] == 1 and pages[0]["period"] == "FY27Q2"
    assert "[doc 1 page 1] results FY27Q2" in rag.pages_text(pages)


def test_a_quarter_without_filings_is_looked_up_a_year_later(toolbox, monkeypatch):
    # nothing is on file for FY26Q2; its figures are the year-ago column of the FY27Q2 filings
    monkeypatch.setattr(rag, "load_models", fake_models)

    alone = rag.retrieve_for_company("hero", ["FY26Q2"], ["revenue"])
    both = rag.retrieve_for_company("hero", ["FY26Q2", "FY27Q2"], ["revenue"])

    assert len(alone) == 1 and alone[0]["document_id"] == 1 and alone[0]["period"] == "FY27Q2"
    assert both == alone


def test_rag_has_no_tool_that_reads_pages(toolbox):
    agent = baselines.make_agent(["hero"], run_id=1, budget=5, name="rag", tools=baselines.RAG_TOOLS)

    result = baselines.run_single_tool(agent, "read_page", {"company": "hero", "document_id": 1, "page": 1})
    specs = baselines.single_agent_specs(["hero"], baselines.RAG_TOOLS)

    assert result.startswith("Unknown tool read_page") and agent["calls_left"] == 4
    names = []
    for item in specs:
        names.append(item["function"]["name"])
    assert names == ["get_xbrl_fact", "calculate", "write_claim", "run_python", "finish"]


def rag_replies(verifier_value: float) -> dict:
    return {
        "rag_queries": [{"content": '["revenue from operations"]'}],
        "rag": [
            {"content": "", "tool_calls": [tool_call("a", "write_claim", HERO_CLAIM)]},
            {"content": "", "tool_calls": [tool_call("b", "finish", {"summary": "See claim 1."})]},
        ],
        "verifier:hero": [
            {"content": "", "tool_calls": [tool_call("v1", "answer", {
                "question": 1, "found": True, "value": verifier_value, "unit": "crore", "document_id": 1,
                "page": 1, "quote": "Revenue from operations 14,687.43 12,500.10"})]},
            {"content": "", "tool_calls": [tool_call("v2", "finish", {"summary": "Answered."})]},
        ],
        "lead": [{"content": "Revenue was 14,687.43 crore [claim 1]."}],
    }


def test_a_rag_run_answers_from_the_retrieved_pages_and_is_verified(toolbox, project_dir, monkeypatch):
    replies = rag_replies(14687.43)
    seen = {}

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        seen.setdefault(agent, []).append({"messages": messages, "tools": kwargs.get("tools")})
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)
    monkeypatch.setattr(rag, "load_models", fake_models)

    result = baselines.run_rag_baseline("What was revenue?", ["hero"], ["FY27Q2"], 24)

    prompt = seen["rag"][0]["messages"][0]["content"]
    assert "[doc 1 page 1] results FY27Q2" in prompt and "Revenue from operations 14,687.43" in prompt
    assert "secret tvs" not in prompt and "associate gain" not in prompt and "# Guides" in prompt
    assert result["finished"] and result["calls_by_company"] == {"hero": 1}
    trace = json.loads((project_dir / "traces" / f"run_{result['run_id']}_rag.json").read_text(encoding="utf-8"))
    assert trace[0] == {"step": "retrieval", "queries": ["revenue from operations"], "pages": {"hero": [[1, 1]]}}
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        claim = session.exec(select(Claim).where(Claim.run_id == run.id)).one()
        assert claim.status == "verified" and claim.found_with == "rag"
        assert run.config["system"] == "rag" and run.status == "done" and run.report


def test_rag_can_say_that_a_figure_is_not_disclosed(toolbox, project_dir, monkeypatch):
    # nothing was retrieved from the presentation, but the retrieval did look through it
    with db.get_session() as session:
        session.add(Document(id=9, company="hero", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="presentation", path="slides.pdf", num_pages=1))
        session.commit()
    replies = rag_replies(0)
    replies["rag"][0]["tool_calls"] = [tool_call("a", "write_claim", {
        "company": "hero", "kind": "not_disclosed", "statement": "Units sold are not disclosed.",
        "metric_label": "units sold", "period": "FY27Q2"})]
    replies["verifier:hero"][0]["tool_calls"] = [tool_call("v1", "answer", {"question": 1, "found": False})]

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)
    monkeypatch.setattr(rag, "load_models", fake_models)

    result = baselines.run_rag_baseline("How many units were sold?", ["hero"], ["FY27Q2"], 24)

    with db.get_session() as session:
        claim = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).one()
        assert claim.kind == "not_disclosed"


def test_a_disagreed_rag_claim_gets_no_retry_and_is_disputed(toolbox, project_dir, monkeypatch):
    replies = rag_replies(12500.10)
    called = []

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        called.append(agent)
        if agent == "lead":
            return {"content": "No verified figures."}
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)
    monkeypatch.setattr(rag, "load_models", fake_models)

    result = baselines.run_rag_baseline("What was revenue?", ["hero"], ["FY27Q2"], 24)

    for agent in called:
        assert not agent.startswith("retry")
    with db.get_session() as session:
        claim = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).one()
        assert claim.status == "disputed" and "no retry in this baseline" in claim.verifier_note
