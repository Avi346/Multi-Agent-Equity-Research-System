import ast
import json
import math
import re
import unicodedata
from difflib import SequenceMatcher

from sqlmodel import select

from equity_research import db, normalise, sandbox, search
from equity_research.db import Claim, Document, Page, Run, TreeNode, XbrlFact

READ_CHARS = 10000
SNIPPET_CHARS = 300
SEARCH_RESULTS = 5
CLAIM_KINDS = ["numeric", "range", "categorical", "quote", "not_disclosed"]
NUMBER = r"\(?\d[\d,]*(?:\.\d+)?\)?"
MINUS_SIGNS = "-\u2013\u2212"


def make_tools(company: str, run_id: int, budget: int) -> dict:
    return {"company": company, "run_id": run_id, "calls_left": budget,
            "finished": False, "closing": False, "summary": "", "seen": {}, "index": None, "index_pages": [],
            "calculations": [], "error": "", "pages_read": []}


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
    # keep the first way the page was found, so a claim records whether search or the tree led to it
    toolbox["seen"].setdefault((document_id, page), "read_page")
    if (document_id, page) not in toolbox["pages_read"]:
        toolbox["pages_read"].append((document_id, page))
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


def search_pages(toolbox: dict, query: str, doc_type: str | None = None, period: str | None = None) -> str:
    if toolbox["index"] is None:
        load_index(toolbox)
    if period:
        period = normalise.to_period(period, company_fy_end(toolbox["company"])) or period
    lines = []
    for position in search.search(toolbox["index"], query, top_k=len(toolbox["index_pages"])):
        page = toolbox["index_pages"][position]
        if doc_type and page["doc_type"] != doc_type:
            continue
        if period and page["period"] != period:
            continue
        toolbox["seen"].setdefault((page["document_id"], page["page"]), "search_pages")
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
    if op == "pct_change" and a <= 0:
        raise ValueError("pct_change is not meaningful when the old value is zero or negative. Use diff.")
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


REQUIRED_FIELDS = {
    "numeric": ["value", "unit", "document_id", "page", "quote"],
    "range": ["value_low", "value_high", "unit", "document_id", "page", "quote"],
    "categorical": ["label", "document_id", "page", "quote"],
    "quote": ["document_id", "page", "quote"],
    "not_disclosed": [],
}
QUOTE_MIN_WORDS = 3
LOW_BUDGET = 3


def squash(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = " ".join(re.sub(r"[^a-z0-9.%]+", " ", text).split())
    # pdf text often splits or joins words, so spaces only count between two numbers
    return re.sub(r"(?<!\d) | (?!\d)", "", text)


def quote_on_page(quote: str, page_texts: list[str]) -> bool:
    quote = squash(quote)
    for text in page_texts:
        if quote in squash(text):
            return True
    return False


def closest_passage(quote: str, text: str) -> str:
    # only a hint for the agent's retry; it never counts as a match
    words = text.split()
    size = len(quote.split())
    best = ""
    best_ratio = 0.0
    for start in range(max(1, len(words) - size + 1)):
        window = " ".join(words[start:start + size])
        ratio = SequenceMatcher(None, quote.lower(), window.lower()).ratio()
        if ratio > best_ratio:
            best = window
            best_ratio = ratio
    return best


def written_negative(quote: str, match: re.Match) -> bool:
    text = match.group()
    if text.startswith("(") and text.endswith(")"):
        return True
    start = match.start()
    if start > 0 and quote[start - 1] in MINUS_SIGNS:
        # a dash right after a letter or digit is a range or a year, like 14-16% or 2025-26
        return start == 1 or not quote[start - 2].isalnum()
    return False


def shows_nil(quote: str) -> bool:
    return re.search(rf"(^|\s)[{MINUS_SIGNS}\u2014](\s|$)|\bnil\b", quote.lower()) is not None


def precision_in_quote(value: float, quote: str) -> int | None:
    if value == 0 and shows_nil(quote):
        return 0
    for match in re.finditer(NUMBER, quote):
        written = match.group().strip("()").replace(",", "")
        if abs(float(written) - abs(value)) >= 1e-9:
            continue
        if written_negative(quote, match) and value > 0:
            continue
        if "." in written:
            return len(written.split(".")[1])
        return 0
    return None


def to_crore_if_money(value: float | None, unit: str) -> tuple[float | None, str]:
    factor = normalise.money_scale(unit)
    if value is None or factor is None:
        return value, unit
    return round(value * factor, 6), "crore"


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
        hint = closest_passage(fields["quote"], page.tables_md or page.text)
        return (f"The quote is not on page {fields['page']}. Closest text on the page: \"{hint}\". "
                "Copy the words exactly.")
    return ""


def unsupported_statement_numbers(statement: str, quote: str, value: float | None) -> list[str]:
    allowed = set(re.findall(r"\d+(?:\.\d+)?", squash(quote)))
    missing = []
    for number in re.findall(r"\d[\d,]*(?:\.\d+)?", without_labels(statement)):
        plain = number.replace(",", "")
        if plain in allowed:
            continue
        if value is not None and abs(float(plain) - abs(value)) < 1e-9:
            continue
        missing.append(number)
    return missing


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
        missing = unsupported_statement_numbers(statement, quote or "", fields["value"])
        if missing:
            return (f"Rejected: the statement has numbers that are not in the quote ({', '.join(missing)}). "
                    "Only state figures the quote shows.")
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


def calculate(toolbox: dict, op: str, a: str, b: str) -> str:
    with db.get_session() as session:
        value_a, reason_a = input_value(session, toolbox, str(a))
        value_b, reason_b = input_value(session, toolbox, str(b))
    if reason_a or reason_b:
        return f"Not calculated: {reason_a or reason_b}"
    try:
        result = compute(op, value_a, value_b)
    except ValueError as error:
        return str(error)
    toolbox["calculations"].append({"op": op, "a": a, "b": b, "result": result})
    return f"{op}({a} = {value_a}, {b} = {value_b}) = {result}"


def allowed_constant(value: float) -> bool:
    if isinstance(value, int) and 0 <= value <= 12:
        return True
    return value > 0 and math.log10(value).is_integer()


def typed_numbers(code: str) -> list[str] | None:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or isinstance(node.value, bool):
            continue
        if isinstance(node.value, str) and re.fullmatch(r"\s*-?[\d,]+(\.\d+)?\s*", node.value):
            found.append(node.value)
        elif isinstance(node.value, int | float) and not allowed_constant(node.value):
            found.append(str(node.value))
    return found


def run_python(toolbox: dict, code: str, inputs: dict, statement: str, metric_label: str, period: str,
               unit: str = "", basis: str = "") -> str:
    if not isinstance(inputs, dict):
        return "Not run: inputs must map names to references, like {\"q2\": \"claim 12\"}."
    numbers = typed_numbers(code)
    if numbers is None:
        return "Not run: the code has a syntax error."
    if numbers:
        return f"Not run: pass numbers through inputs, not in the code (found {', '.join(numbers)})."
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


def without_labels(text: str) -> str:
    # claim ids, period labels and years are not figures
    text = re.sub(r"\bclaims?\s+\d+(\s*(,|and|&|to|-|\u2013)\s*\d+)*", " ", text)
    text = re.sub(r"\b(19|20)\d{2}\s*[-\u2013/]\s*\d{2,4}\b", " ", text)
    text = re.sub(r"\bFY\s?'?\d{2,4}(Q[1-4]|H[12]|M9)?\b|\b(Q[1-4]|H[12]|9M|M9)\b", " ", text)
    return re.sub(r"\b(19|20)\d{2}\b", " ", text)


def finish(toolbox: dict, summary: str) -> str:
    # figures belong in claims, so the summary may only point to them ("claim 3") and name periods
    if re.search(r"\d", without_labels(summary)):
        return "Not finished: keep numbers out of the summary and refer to claims instead, like 'see claim 3'."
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


def run_tool(toolbox: dict, name: str, args: dict | str) -> str:
    if toolbox["finished"]:
        return "The investigation is finished. No more tool calls."
    # finish is free, so an agent that ran out of budget can still end with a summary
    if toolbox["calls_left"] <= 0 and name != "finish":
        return "Budget used up. No more tool calls. Call finish now."
    if name != "finish":
        toolbox["calls_left"] -= 1
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except json.JSONDecodeError:
            args = None
    if name not in TOOLS:
        result = f"Unknown tool {name}."
    elif not isinstance(args, dict):
        result = f"The arguments for {name} were not a valid JSON object."
    else:
        try:
            result = TOOLS[name](toolbox, **args)
        except TypeError as error:
            result = f"Bad arguments for {name}: {error}"
    left = toolbox["calls_left"]
    if 0 < left <= LOW_BUDGET and not toolbox["finished"]:
        return f"{result}\n(tool calls left: {left}. Save your remaining claims now, then call finish.)"
    return f"{result}\n(tool calls left: {left})"
