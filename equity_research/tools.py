import json
import math
import re
from difflib import SequenceMatcher

from sqlmodel import select

from equity_research import db, normalise, sandbox, search
from equity_research.db import Claim, Document, Page, Run, TreeNode, XbrlFact

READ_CHARS = 6000
SNIPPET_CHARS = 300
SEARCH_RESULTS = 5
FUZZY_MIN_RATIO = 0.9
CLAIM_KINDS = ["numeric", "range", "categorical", "quote", "not_disclosed"]
NUMBER = r"\(?-?\d[\d,]*(?:\.\d+)?\)?"


def make_tools(company: str, run_id: int, budget: int) -> dict:
    return {"company": company, "run_id": run_id, "calls_left": budget,
            "finished": False, "summary": "", "seen": {}, "index": None, "index_pages": []}


def own_document(session, toolbox: dict, document_id: int) -> Document | None:
    document = session.get(Document, document_id)
    if document is None or document.company != toolbox["company"]:
        return None
    return document


def list_documents(toolbox: dict) -> str:
    with db.get_session() as session:
        documents = session.exec(select(Document).where(Document.company == toolbox["company"])
                                 .order_by(Document.period, Document.doc_type)).all()
    lines = []
    for document in documents:
        lines.append(f"[doc {document.id}] {document.doc_type} {document.period} ({document.num_pages} pages)")
    return "\n".join(lines) or "No documents."


def navigate_tree(toolbox: dict, document_id: int, node_id: int | None = None) -> str:
    with db.get_session() as session:
        if own_document(session, toolbox, document_id) is None:
            return f"Document {document_id} is not one of {toolbox['company']}'s documents."
        nodes = session.exec(select(TreeNode).where(TreeNode.document_id == document_id,
                                                    TreeNode.parent_id == node_id)
                             .order_by(TreeNode.page_start)).all()
    lines = []
    for node in nodes:
        line = f"[node {node.id}] {node.title} (pages {node.page_start}-{node.page_end})"
        if node.summary:
            line += f": {node.summary}"
        lines.append(line)
    return "\n".join(lines) or "No sections here. Use read_page."


def read_page(toolbox: dict, document_id: int, page: int) -> str:
    with db.get_session() as session:
        if own_document(session, toolbox, document_id) is None:
            return f"Document {document_id} is not one of {toolbox['company']}'s documents."
        row = session.exec(select(Page).where(Page.document_id == document_id, Page.page_number == page)).first()
    if row is None:
        return f"Document {document_id} has no page {page}."
    toolbox["seen"][(document_id, page)] = "read_page"
    text = row.tables_md or row.text
    if len(text) > READ_CHARS:
        text = text[:READ_CHARS] + "\n[page cut short]"
    return f"Doc {document_id}, page {page}:\n{text}"


def load_index(toolbox: dict) -> None:
    with db.get_session() as session:
        rows = session.exec(select(Page, Document).join(Document, Page.document_id == Document.id)
                            .where(Document.company == toolbox["company"])).all()
    texts = []
    pages = []
    for page, document in rows:
        texts.append(page.text)
        pages.append({"document_id": document.id, "page": page.page_number,
                      "doc_type": document.doc_type, "period": document.period, "text": page.text})
    toolbox["index"] = search.build_index(texts)
    toolbox["index_pages"] = pages


def snippet(text: str, query: str) -> str:
    words = " ".join(text.split())
    start = 0
    for term in search.tokenize(query):
        position = words.lower().find(term)
        if position >= 0:
            start = max(0, position - SNIPPET_CHARS // 3)
            break
    return words[start:start + SNIPPET_CHARS]


def search_pages(toolbox: dict, query: str, doc_type: str | None = None) -> str:
    if toolbox["index"] is None:
        load_index(toolbox)
    lines = []
    for position in search.search(toolbox["index"], query, top_k=len(toolbox["index_pages"])):
        page = toolbox["index_pages"][position]
        if doc_type and page["doc_type"] != doc_type:
            continue
        toolbox["seen"][(page["document_id"], page["page"])] = "search_pages"
        lines.append(f"[doc {page['document_id']} page {page['page']}] {page['doc_type']} {page['period']}: "
                     f"{snippet(page['text'], query)}")
        if len(lines) == SEARCH_RESULTS:
            break
    return "\n".join(lines) or "No pages matched."


def company_fy_end(company: str) -> str:
    with db.get_session() as session:
        document = session.exec(select(Document).where(Document.company == company)).first()
    if document is None:
        return "March"
    return document.fy_end


def get_xbrl_fact(toolbox: dict, metric: str, period: str, basis: str) -> str:
    period = normalise.to_period(period, company_fy_end(toolbox["company"])) or period
    basis = normalise.to_basis(basis) or basis
    with db.get_session() as session:
        fact = session.exec(select(XbrlFact).where(XbrlFact.company == toolbox["company"],
                                                   XbrlFact.metric == metric, XbrlFact.period == period,
                                                   XbrlFact.basis == basis)).first()
    if fact is None:
        return f"No XBRL fact for {metric} {period} {basis}."
    checks = "checks passed" if fact.checks_passed else "checks FAILED, do not use"
    return f"XBRL {metric} {period} {basis}: {fact.value_crore} crore ({checks})"


def compute(op: str, a: float, b: float) -> float:
    if op in ["ratio", "margin", "share"] and b == 0:
        raise ValueError(f"Cannot do {op}: dividing by zero.")
    if op == "pct_change" and a == 0:
        raise ValueError("Cannot do pct_change: the old value is zero.")
    if op == "pct_change":
        result = (b - a) / abs(a) * 100
    elif op == "diff":
        result = a - b
    elif op == "ratio":
        result = a / b
    elif op in ["margin", "share"]:
        result = a / b * 100
    elif op == "sum":
        result = a + b
    else:
        raise ValueError(f"Unknown op {op}. Use pct_change, diff, ratio, margin, share or sum.")
    return round(result, 4)


def calculate(toolbox: dict, op: str, a: float, b: float) -> str:
    try:
        return f"{op}({a}, {b}) = {compute(op, a, b)}"
    except ValueError as error:
        return str(error)


REQUIRED_FIELDS = {
    "numeric": ["value", "unit", "document_id", "page", "quote"],
    "range": ["value_low", "value_high", "unit", "document_id", "page", "quote"],
    "categorical": ["label", "document_id", "page", "quote"],
    "quote": ["document_id", "page", "quote"],
    "not_disclosed": [],
}
QUOTE_MIN_WORDS = 3


def squash(text: str) -> str:
    text = re.sub(r"(?<=\d),(?=\d)", "", text.lower())
    return " ".join(re.sub(r"[^a-z0-9.%]+", " ", text).split())


def numbers_in(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def quote_on_page(quote: str, page_texts: list[str]) -> bool:
    quote = squash(quote)
    quote_words = quote.split()
    for text in page_texts:
        page = squash(text)
        if quote in page:
            return True
        page_words = page.split()
        for start in range(len(page_words) - len(quote_words) + 1):
            window = " ".join(page_words[start:start + len(quote_words)])
            # a near match is fine for words, but every number must be exactly on the page
            close = SequenceMatcher(None, quote, window).ratio() >= FUZZY_MIN_RATIO
            if close and numbers_in(quote) <= numbers_in(window):
                return True
    return False


def precision_in_quote(value: float, quote: str) -> int | None:
    for match in re.finditer(NUMBER, quote):
        written = match.group().strip("()").lstrip("-").replace(",", "")
        if abs(float(written) - abs(value)) < 1e-9:
            if "." in written:
                return len(written.split(".")[1])
            return 0
    return None


def to_crore_if_money(value: float | None, unit: str) -> tuple[float | None, str]:
    if value is None or "per" in unit.lower().split() or "/" in unit:
        return value, unit
    try:
        return normalise.to_crore(value, unit), "crore"
    except ValueError:
        return value, unit


def check_citation(session, toolbox: dict, fields: dict) -> str:
    if own_document(session, toolbox, fields["document_id"]) is None:
        return f"Document {fields['document_id']} is not one of {toolbox['company']}'s documents."
    page = session.exec(select(Page).where(Page.document_id == fields["document_id"],
                                           Page.page_number == fields["page"])).first()
    if page is None:
        return f"Document {fields['document_id']} has no page {fields['page']}."
    if len(fields["quote"].split()) < QUOTE_MIN_WORDS:
        return f"The quote is too short. Copy at least {QUOTE_MIN_WORDS} words from the page."
    if not quote_on_page(fields["quote"], [page.text, page.tables_md]):
        return f"The quote is not on page {fields['page']}. Copy it exactly from read_page."
    return ""


def check_values(kind: str, fields: dict) -> tuple[str, int | None]:
    if kind == "numeric":
        precision = precision_in_quote(fields["value"], fields["quote"])
        if precision is None:
            return f"The value {fields['value']} is not in the quote.", None
        return "", precision
    if kind == "range":
        if fields["value_low"] > fields["value_high"]:
            return "value_low is bigger than value_high.", None
        low = precision_in_quote(fields["value_low"], fields["quote"])
        high = precision_in_quote(fields["value_high"], fields["quote"])
        if low is None or high is None:
            return "Both ends of the range must be in the quote.", None
        return "", max(low, high)
    if kind == "categorical" and squash(fields["label"]) not in squash(fields["quote"]):
        return f"The label '{fields['label']}' is not in the quote.", None
    return "", None


def write_claim(toolbox: dict, kind: str, statement: str, metric_label: str, period: str, basis: str = "",
                document_id: int | None = None, page: int | None = None, quote: str | None = None,
                value: float | None = None, value_low: float | None = None, value_high: float | None = None,
                unit: str | None = None, label: str | None = None) -> str:
    if kind not in CLAIM_KINDS:
        return f"Rejected: kind must be one of {', '.join(CLAIM_KINDS)}."
    fields = {"document_id": document_id, "page": page, "quote": quote, "value": value,
              "value_low": value_low, "value_high": value_high, "unit": unit, "label": label}
    missing = []
    for name in REQUIRED_FIELDS[kind]:
        if fields[name] in [None, ""]:
            missing.append(name)
    if missing:
        return f"Rejected: a {kind} claim needs {', '.join(missing)}."
    try:
        for name in ["value", "value_low", "value_high"]:
            if fields[name] is not None:
                fields[name] = float(str(fields[name]).replace(",", ""))
    except ValueError:
        return "Rejected: values must be plain numbers."
    normal_period = normalise.to_period(period, company_fy_end(toolbox["company"]))
    if normal_period is None:
        return f"Rejected: could not understand the period '{period}'. Use a form like FY27Q2."

    precision = None
    with db.get_session() as session:
        if kind != "not_disclosed":
            reason = check_citation(session, toolbox, fields)
            if reason:
                return f"Rejected: {reason}"
            reason, precision = check_values(kind, fields)
            if reason:
                return f"Rejected: {reason}"
        stored_value, stored_unit = to_crore_if_money(fields["value"], unit or "")
        stored_low, _ = to_crore_if_money(fields["value_low"], unit or "")
        stored_high, _ = to_crore_if_money(fields["value_high"], unit or "")
        claim = Claim(run_id=toolbox["run_id"], company=toolbox["company"], kind=kind, statement=statement,
                      metric_label=metric_label, value=stored_value, value_low=stored_low, value_high=stored_high,
                      label=label, unit=stored_unit or None, precision=precision, period=normal_period,
                      basis=normalise.to_basis(basis), document_id=document_id, page=page, quote=quote,
                      quote_found=kind != "not_disclosed", found_with=toolbox["seen"].get((document_id, page)))
        session.add(claim)
        session.commit()
        claim_id = claim.id
    return f"Claim {claim_id} saved, waiting for verification."


USABLE_CLAIM_STATUSES = ["pending", "verified"]


def input_value(session, toolbox: dict, reference: str) -> tuple[float | None, str]:
    words = reference.split()
    if len(words) == 2 and words[0] == "claim" and words[1].isdigit():
        claim = session.get(Claim, int(words[1]))
        if claim is None or claim.run_id != toolbox["run_id"] or claim.company != toolbox["company"]:
            return None, f"{reference} is not one of this investigation's claims."
        if claim.status not in USABLE_CLAIM_STATUSES or claim.value is None:
            return None, f"{reference} has no usable value."
        return claim.value, ""
    if len(words) == 4 and words[0] == "xbrl":
        fact = session.exec(select(XbrlFact).where(XbrlFact.company == toolbox["company"],
                                                   XbrlFact.metric == words[1], XbrlFact.period == words[2],
                                                   XbrlFact.basis == words[3])).first()
        if fact is None or not fact.checks_passed:
            return None, f"{reference} is not a checked XBRL fact."
        return fact.value_crore, ""
    return None, f"'{reference}' should look like 'claim 12' or 'xbrl revenue FY27Q2 consolidated'."


def run_python(toolbox: dict, code: str, inputs: dict, statement: str, metric_label: str, period: str,
               unit: str = "", basis: str = "") -> str:
    if not isinstance(inputs, dict):
        return "Not run: inputs must map names to references, like {\"q2\": \"claim 12\"}."
    values = {}
    with db.get_session() as session:
        for name, reference in inputs.items():
            value, reason = input_value(session, toolbox, str(reference))
            if reason:
                return f"Not run: {reason}"
            values[name] = value
    outcome = sandbox.run_python(code, values)
    if not outcome["ok"]:
        return f"The code failed: {outcome['error']}\n{outcome['stdout']}"
    result = outcome["result"]
    if isinstance(result, bool) or not isinstance(result, int | float) or not math.isfinite(result):
        return f"Output:\n{outcome['stdout']}\nresult = {result!r}. Set result to one number to save it as a claim."
    with db.get_session() as session:
        claim = Claim(run_id=toolbox["run_id"], company=toolbox["company"], kind="numeric", statement=statement,
                      metric_label=metric_label, value=result, unit=unit or None,
                      period=normalise.to_period(period, company_fy_end(toolbox["company"])) or period,
                      basis=normalise.to_basis(basis), source="computed",
                      code=f"# inputs: {json.dumps(inputs)}\n{code}")
        session.add(claim)
        session.commit()
        claim_id = claim.id
    return f"result = {result}. Saved as computed claim {claim_id}.\n{outcome['stdout']}"


def add_lead(toolbox: dict, description: str, where_to_look: str) -> str:
    with db.get_session() as session:
        run = session.get(Run, toolbox["run_id"])
        if run is None:
            return f"Run {toolbox['run_id']} not found."
        lead = {"company": toolbox["company"], "description": description, "where_to_look": where_to_look}
        run.leads = run.leads + [lead]
        session.add(run)
        session.commit()
    return "Lead saved."


def finish(toolbox: dict, summary: str) -> str:
    toolbox["finished"] = True
    toolbox["summary"] = summary
    return "Investigation finished."


TOOLS = {
    "list_documents": list_documents,
    "navigate_tree": navigate_tree,
    "read_page": read_page,
    "search_pages": search_pages,
    "get_xbrl_fact": get_xbrl_fact,
    "calculate": calculate,
    "write_claim": write_claim,
    "run_python": run_python,
    "add_lead": add_lead,
    "finish": finish,
}


def is_done(toolbox: dict) -> bool:
    return toolbox["finished"] or toolbox["calls_left"] <= 0


def run_tool(toolbox: dict, name: str, args: dict) -> str:
    if toolbox["finished"]:
        return "The investigation is finished. No more tool calls."
    if toolbox["calls_left"] <= 0:
        return "Budget used up. No more tool calls."
    toolbox["calls_left"] -= 1
    if name not in TOOLS:
        result = f"Unknown tool {name}."
    else:
        try:
            result = TOOLS[name](toolbox, **args)
        except TypeError as error:
            result = f"Bad arguments for {name}: {error}"
    return f"{result}\n(tool calls left: {toolbox['calls_left']})"
