import json

import openai
from sqlmodel import select

from equity_research import config, db, llm, normalise, search
from equity_research.db import Document, Page
from equity_research.tools import READ_CHARS, company_fy_end

EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
RERANKER_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
CHUNK_CHARS = 1500
CHUNK_OVERLAP = 200
# the usual constant for reciprocal rank fusion: a lower rank counts less, but never nothing
FUSION_K = 60
CANDIDATES = 30
PAGES_PER_PERIOD = 8
MAX_QUERIES = 4
MAX_QUERY_CHARS = 200
QUERY_PROMPT = """You write search queries for a search engine over one Indian listed company's filings (quarterly results, investor presentations, earnings call transcripts, annual reports).

Question: {question}

Write 1 to 4 short search queries that would find the pages needed to answer it: the figures and the explanations. Reply with only a JSON list of strings."""

models = {}


def load_models() -> dict:
    # loaded on first use only, so the tests and CI never need torch or a model download
    if not models:
        from sentence_transformers import CrossEncoder, SentenceTransformer
        embedder = SentenceTransformer(EMBEDDING_MODEL)
        reranker = CrossEncoder(RERANKER_MODEL)

        def embed(texts: list[str]) -> list[list[float]]:
            return embedder.encode(texts, normalize_embeddings=True).tolist()

        def rerank(query: str, texts: list[str]) -> list[float]:
            pairs = []
            for text in texts:
                pairs.append((query, text))
            return reranker.predict(pairs).tolist()

        models["embed"] = embed
        models["rerank"] = rerank
    return models


def parse_queries(content: str | None, question: str) -> list[str]:
    # the model's queries are used only if they are a list of short texts; otherwise the question is the query
    if not content or "[" not in content or "]" not in content:
        return [question]
    try:
        parsed = json.loads(content[content.index("["):content.rindex("]") + 1])
    except json.JSONDecodeError:
        return [question]
    if not isinstance(parsed, list):
        return [question]
    queries = []
    for item in parsed:
        if not isinstance(item, str):
            return [question]
        item = " ".join(item.split())
        if item and len(item) <= MAX_QUERY_CHARS and item not in queries:
            queries.append(item)
    if not queries:
        return [question]
    return queries[:MAX_QUERIES]


def write_queries(question: str, run_id: int) -> list[str]:
    provider, model = config.MAIN_MODEL
    messages = [{"role": "user", "content": QUERY_PROMPT.replace("{question}", question)}]
    try:
        reply = llm.call_llm(provider, model, messages, run_id=str(run_id), agent="rag_queries")
    except openai.APIError:
        return [question]
    return parse_queries(reply["content"], question)


def company_pages(company: str, period: str) -> list[dict]:
    # only this company's pages from this period's documents can ever be retrieved
    with db.get_session() as session:
        rows = session.exec(select(Page, Document).join(Document, Page.document_id == Document.id)
                            .where(Document.company == company, Document.period == period)
                            .order_by(Document.id, Page.page_number)).all()
    pages = []
    for page, document in rows:
        shown = page.tables_md
        if not shown:
            shown = page.text
        pages.append({"document_id": document.id, "page": page.page_number, "doc_type": document.doc_type,
                      "period": document.period, "text": page.text, "shown": shown})
    return pages


def make_chunks(pages: list[dict]) -> list[dict]:
    # pages are scored in pieces, so a table at the bottom of a long page is not drowned by the rest
    chunks = []
    for position, page in enumerate(pages):
        text = " ".join(page["text"].split())
        start = 0
        while start < len(text):
            chunks.append({"page": position, "text": text[start:start + CHUNK_CHARS]})
            if start + CHUNK_CHARS >= len(text):
                break
            start += CHUNK_CHARS - CHUNK_OVERLAP
    return chunks


def rank_by_similarity(vectors: list[list[float]], query_vector: list[float]) -> list[int]:
    # the vectors are normalised, so the dot product is the cosine similarity
    scored = []
    for position, vector in enumerate(vectors):
        score = 0.0
        for a, b in zip(vector, query_vector):
            score += a * b
        scored.append((score, position))
    scored.sort(key=sort_key)
    ranking = []
    for score, position in scored:
        ranking.append(position)
    return ranking


def fuse(rankings: list[list[int]]) -> list[int]:
    # reciprocal rank fusion: a chunk near the top of several rankings beats one at the top of only one
    scores = {}
    for ranking in rankings:
        for rank, position in enumerate(ranking):
            scores[position] = scores.get(position, 0.0) + 1 / (FUSION_K + rank + 1)
    scored = []
    for position, score in scores.items():
        scored.append((score, position))
    scored.sort(key=sort_key)
    fused = []
    for score, position in scored:
        fused.append(position)
    return fused


def sort_key(item: tuple[float, int]) -> tuple[float, int]:
    # highest score first; on a tie the earlier chunk wins, so the order never depends on chance
    score, position = item
    return (-score, position)


def retrieve(pages: list[dict], queries: list[str], found: dict) -> list[dict]:
    chunks = make_chunks(pages)
    if not chunks:
        return []
    texts = []
    for chunk in chunks:
        texts.append(chunk["text"])
    index = search.build_index(texts)
    vectors = found["embed"](texts)
    query_vectors = found["embed"](queries)
    rankings = []
    for number, query in enumerate(queries):
        rankings.append(search.search(index, query, top_k=len(texts)))
        rankings.append(rank_by_similarity(vectors, query_vectors[number]))
    candidates = fuse(rankings)[:CANDIDATES]
    candidate_texts = []
    for position in candidates:
        candidate_texts.append(texts[position])
    # the reranker reads each query with each candidate; a chunk keeps its best score over the queries
    best = {}
    for query in queries:
        scores = found["rerank"](query, candidate_texts)
        for number, position in enumerate(candidates):
            if position not in best or scores[number] > best[position]:
                best[position] = scores[number]
    scored = []
    for position, score in best.items():
        scored.append((score, position))
    scored.sort(key=sort_key)
    chosen = []
    for score, position in scored:
        page = chunks[position]["page"]
        if page not in chosen:
            chosen.append(page)
        if len(chosen) == PAGES_PER_PERIOD:
            break
    result = []
    for page in chosen:
        result.append(pages[page])
    return result


def retrieve_for_company(company: str, periods: list[str], queries: list[str]) -> list[dict]:
    found = load_models()
    fy_end = company_fy_end(company)
    pages = []
    done = []
    for period in periods:
        normal_period = normalise.to_period(period, fy_end)
        if normal_period is None:
            normal_period = period
        # the same quarter written twice ("FY27Q2", "Q2 FY27") is searched once
        if normal_period in done:
            continue
        done.append(normal_period)
        pages += retrieve(company_pages(company, normal_period), queries, found)
    return pages


def pages_text(pages: list[dict]) -> str:
    if not pages:
        return "No pages found."
    blocks = []
    for page in pages:
        text = page["shown"]
        if len(text) > READ_CHARS:
            text = text[:READ_CHARS] + "\n[page cut short]"
        blocks.append(f"[doc {page['document_id']} page {page['page']}] {page['doc_type']} {page['period']}\n{text}")
    return "\n\n".join(blocks)
