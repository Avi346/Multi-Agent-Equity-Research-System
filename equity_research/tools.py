import ast
import json
import math
import re
import unicodedata
from difflib import SequenceMatcher

from sqlalchemy.exc import ProgrammingError
from sqlmodel import select

from equity_research import config, db, normalise, sandbox, search
from equity_research.db import Claim, Document, Page, Run, TreeNode, XbrlFact
from equity_research.pdf_text import CHART_NUMBER, PERIOD

READ_CHARS = 10000
SNIPPET_CHARS = 300
SNIPPET_WORDS = 45
SNIPPET_STEP = 15
SEARCH_RESULTS = 5
HINT_CHARS = 300
CLAIM_KINDS = ["numeric", "range", "categorical", "quote", "not_disclosed"]
FIGURE_KINDS = ["numeric", "range"]
NUMBER = r"\(?\d[\d,]*(?:\.\d+)?\)?"
MINUS_SIGNS = "-\u2013\u2212"
# cells of a slide: only a period, and a period with its chart values, like "Q1FY27: 1,130 / 129"
PERIOD_ALONE = rf"(?:^|\| ){PERIOD}(?: \||$)"
PLACED_VALUES = rf"{PERIOD}: ({CHART_NUMBER}(?: / {CHART_NUMBER})*)(?: \||$)"


# the verifier can read and answer its questions, but it can never write or use claims
TOOLS_BY_ROLE = {
    "investigator": ["list_documents", "navigate_tree", "read_page", "search_pages", "get_xbrl_fact",
                     "calculate", "write_claim", "run_python", "add_lead", "finish"],
    # no get_xbrl_fact: an answer must quote a page, so XBRL figures would only be remembered, never cited
    "verifier": ["list_documents", "navigate_tree", "read_page", "search_pages", "answer", "finish"],
    # the investigator's second look at its disagreed claims: it can only revise or keep them, not add new ones
    "retry": ["list_documents", "navigate_tree", "read_page", "search_pages", "get_xbrl_fact", "revise_claim",
              "recompute_claim", "keep_claim", "finish"],
}


# what each role saves and with which tool, for the budget messages
SAVING = {"investigator": ("claims", "write_claim"), "verifier": ("answers", "answer"),
          "retry": ("decisions", "revise_claim, recompute_claim or keep_claim")}


def make_tools(company: str, run_id: int, budget: int, role: str = "investigator", round_number: int = 1) -> dict:
    # the last third of the budget is kept for saving claims (or answers)
    return {"company": company, "companies": [company], "run_id": run_id, "role": role, "round": round_number,
            "allowed": TOOLS_BY_ROLE[role], "calls_left": budget, "writing_reserve": math.ceil(budget / 3),
            "free_turns": 0, "last_calls": [], "finished": False, "finish_refused": False, "closing": False,
            "closing_turns": 0, "summary": "", "seen": {}, "index": None, "index_pages": [],
            "calculations": [], "error": "", "pages_read": [], "questions": {}, "question_texts": {},
            "question_periods": {}, "answers": {},
            "retry_ids": [], "revised": {}, "kept": [], "searched": [], "repeat_id": 0}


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
    if not lines:
        return "No documents."
    return "\n".join(lines)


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
    if not lines:
        return "No sections here. Use read_page."
    return "\n".join(lines)


def page_as_read(page: Page, doc_type: str) -> str:
    text = page.tables_md
    if not text:
        text = page.text
    if len(text) > READ_CHARS:
        return text[:READ_CHARS] + "\n[page cut short]"
    if doc_type != "presentation" or page.from_image or len(text) + len(page.text) > READ_CHARS:
        return text
    # a period without a value beside it may belong to a chart that could not be matched. The plain text keeps such
    # a chart's values in the order they were drawn, while the rows above sort them by the height of the bars
    if re.search(PERIOD_ALONE, text, flags=re.MULTILINE):
        text += ("\n\nThe same page as plain text, without the values already placed above. Use it only for a chart "
                 "whose values are not beside their periods: here they are usually in the same order as the periods "
                 f"named after them.\n{without_placed_values(page.text, page.tables_md)}")
    return text


def without_placed_values(text: str, rows: str) -> str:
    # in the plain text a chart's values can stand right under another chart's name, and the verifier took them for
    # that chart. Values the rows already give beside their periods are left out of it
    placed = []
    for values in re.findall(PLACED_VALUES, rows, flags=re.MULTILINE):
        placed += values.split(" / ")
    lines = []
    for line in text.splitlines():
        lines.append(line.strip())
    kept = []
    for line in lines:
        # a number printed more often than it was placed may belong to another chart too, so it stays
        if line not in placed or lines.count(line) > placed.count(line):
            kept.append(line)
    return "\n".join(kept)


def open_page(toolbox: dict, document_id: int, page: int) -> tuple[bool, str]:
    with db.get_session() as session:
        document = own_document(session, toolbox, document_id)
        if document is None:
            return False, f"Document {document_id} is not one of {toolbox['company']}'s documents."
        row = session.exec(select(Page).where(Page.document_id == document_id, Page.page_number == page)).first()
    if row is None:
        return False, f"Document {document_id} has no page {page}."
    # keep the first way the page was found, so a claim records whether search or the tree led to it
    toolbox["seen"].setdefault((document_id, page), "read_page")
    if (document_id, page) not in toolbox["pages_read"]:
        toolbox["pages_read"].append((document_id, page))
    return True, f"Doc {document_id}, page {page}:\n{page_as_read(row, document.doc_type)}"


def read_page(toolbox: dict, document_id: int, page: int) -> str:
    opened, text = open_page(toolbox, document_id, page)
    # in v1 and on dev, verifiers read a page holding several answers, saved one and wandered off
    if opened and toolbox["role"] == "verifier" and unanswered_questions(toolbox):
        numbers = []
        for number in unanswered_questions(toolbox):
            numbers.append(str(number))
        text += (f"\n\nQuestions still open: {', '.join(numbers)}. Answer every one this page shows now, "
                 "before reading anything else.")
    return text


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
    # the stretch of the page with the most of the query's words; a stretch with figures wins a tie
    words = text.split()
    wanted = set(search.tokenize(query))
    marks = []
    for word in words:
        marks.append(wanted & set(search.tokenize(word)))
    best_start = 0
    best_score = (-1, False)
    for start in range(0, max(1, len(words) - SNIPPET_WORDS + SNIPPET_STEP), SNIPPET_STEP):
        found = set()
        for mark in marks[start:start + SNIPPET_WORDS]:
            found |= mark
        has_figure = re.search(r"\d[.,]\d", " ".join(words[start:start + SNIPPET_WORDS])) is not None
        if (len(found), has_figure) > best_score:
            best_score = (len(found), has_figure)
            best_start = start
    return " ".join(words[best_start:best_start + SNIPPET_WORDS])[:SNIPPET_CHARS]


def find_pages(toolbox: dict, query: str, doc_types: list[str], period: str | None, limit: int) -> list[dict]:
    if toolbox["index"] is None:
        load_index(toolbox)
    found = []
    for position in search.search(toolbox["index"], query, top_k=len(toolbox["index_pages"])):
        page = toolbox["index_pages"][position]
        if doc_types and page["doc_type"] not in doc_types:
            continue
        if period and page["period"] != period:
            continue
        toolbox["seen"].setdefault((page["document_id"], page["page"]), "search_pages")
        found.append(page)
        if len(found) == limit:
            break
    return found


def found_line(page: dict, query: str) -> str:
    return (f"[doc {page['document_id']} page {page['page']}] {page['doc_type']} {page['period']}: "
            f"{snippet(page['text'], query)}")


def search_pages(toolbox: dict, query: str, doc_type: str | None = None, period: str | None = None) -> str:
    if period:
        normal_period = normalise.to_period(period, company_fy_end(toolbox["company"]))
        if normal_period is not None:
            period = normal_period
    doc_types = []
    if doc_type:
        doc_types = [doc_type]
    lines = []
    for page in find_pages(toolbox, query, doc_types, period, SEARCH_RESULTS):
        lines.append(found_line(page, query))
    if not lines and period and not period_has_documents(toolbox, period):
        return no_documents_for_period(period)
    toolbox["searched"].append((doc_type, period))
    if not lines:
        return "No pages matched."
    return "\n".join(lines)


def period_has_documents(toolbox: dict, period: str) -> bool:
    for page in toolbox["index_pages"]:
        if page["period"] == period:
            return True
    return False


def documents_period(toolbox: dict, period: str) -> str:
    # an older quarter has no filings here; its figures are the year-ago column of the filings a year later
    normal_period = normalise.to_period(period, company_fy_end(toolbox["company"]))
    if normal_period is not None:
        period = normal_period
    match = re.fullmatch(r"FY(\d{2})(Q[1-4])", period)
    if match is None:
        return period
    with db.get_session() as session:
        document = session.exec(select(Document).where(Document.company == toolbox["company"],
                                                       Document.period == period)).first()
    if document is not None:
        return period
    return f"FY{int(match.group(1)) + 1:02d}{match.group(2)}"


def no_documents_for_period(period: str) -> str:
    # the filings start at FY26Q3, so an older quarter only appears as the "same quarter last year"
    # column of the results a year later; searching with its own period finds nothing
    match = re.fullmatch(r"FY(\d{2})(Q[1-4])", period)
    if match is None:
        return f"No pages matched: no document is for {period}."
    later = f"FY{int(match.group(1)) + 1:02d}{match.group(2)}"
    return (f"No pages matched: no document is for {period}. Its figures are in the results for {later}, in the "
            f"column for the same quarter last year. Search with period {later} and read that column.")


def company_fy_end(company: str) -> str:
    with db.get_session() as session:
        document = session.exec(select(Document).where(Document.company == company)).first()
    if document is None:
        return "March"
    return document.fy_end


def get_xbrl_fact(toolbox: dict, metric: str, period: str, basis: str) -> str:
    normal_period = normalise.to_period(period, company_fy_end(toolbox["company"]))
    if normal_period is not None:
        period = normal_period
    normal_basis = normalise.to_basis(basis)
    if normal_basis is not None:
        basis = normal_basis
    with db.get_session() as session:
        fact = session.exec(select(XbrlFact).where(XbrlFact.company == toolbox["company"],
                                                   XbrlFact.metric == metric, XbrlFact.period == period,
                                                   XbrlFact.basis == basis)).first()
    if fact is None:
        return f"No XBRL fact for {metric} {period} {basis}."
    checks = "checks passed"
    if not fact.checks_passed:
        checks = "checks FAILED, do not use"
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
# XBRL facts are already checked and usable like a saved claim, so get_xbrl_fact stays open
READING_TOOLS = ["list_documents", "navigate_tree", "read_page", "search_pages"]


def squash(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = " ".join(re.sub(r"[^a-z0-9.%]+", " ", text).split())
    # pdf text often splits or joins words, so spaces only count between two numbers
    return re.sub(r"(?<!\d) | (?!\d)", "", text)


def quote_on_page(quote: str, page_texts: list[str]) -> bool:
    quote = squash(quote)
    # "- - -" has nothing to look for, and would be found on every page
    if quote == "":
        return False
    for text in page_texts:
        if quote in squash(text):
            return True
    return False


def closest_passage(quote: str, text: str) -> str:
    # only a hint for the agent's retry; it never counts as a match.
    # whole lines are returned, so a table row comes back complete and can be copied as it is
    lines = text.splitlines()
    words = []
    line_of_word = []
    for number, line in enumerate(lines):
        for word in line.split():
            words.append(word)
            line_of_word.append(number)
    if not words:
        return ""

    size = len(quote.split())
    best_start = 0
    best_ratio = -1.0
    for start in range(max(1, len(words) - size + 1)):
        window = " ".join(words[start:start + size])
        ratio = SequenceMatcher(None, quote.lower(), window.lower()).ratio()
        if ratio > best_ratio:
            best_start = start
            best_ratio = ratio

    best_end = min(best_start + size, len(words)) - 1
    passage = []
    for number in range(line_of_word[best_start], line_of_word[best_end] + 1):
        passage.append(lines[number])
    passage = " ".join(" ".join(passage).split())
    return passage[:HINT_CHARS]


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
    # a dash is a printed zero in a place of its own: at the end, or before a bar, another dash or a number.
    # the dash in "Non - Census Beds" only joins two words
    dash = rf"[{MINUS_SIGNS}\u2014]"
    alone = rf"(^|[\s|]){dash}(\s*($|\|)|\s+({dash}(\s|\||$)|[\d(]))"
    return re.search(alone, quote) is not None or re.search(r"\bnil\b", quote.lower()) is not None


def precision_in_quote(value: float, quote: str) -> int | None:
    if value == 0 and shows_nil(quote):
        return 0
    # the 27 in "Q1FY27: 540" is not a figure
    quote = without_periods(quote)
    for match in re.finditer(NUMBER, quote):
        written = match.group().strip("()").replace(",", "")
        # the 000 in "Volumes ('000)" is a unit, not a zero
        if re.fullmatch("00+", written):
            continue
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


def stored_precision(precision: int | None, unit: str) -> int | None:
    # precision is counted in the quote's unit; once lakh becomes crore, two more decimals are exact
    factor = normalise.money_scale(unit)
    if precision is None or factor is None:
        return precision
    return precision - round(math.log10(factor))


def stored_figures(fields: dict, precision: int | None) -> dict:
    unit = fields["unit"]
    if unit is None:
        unit = ""
    value, stored_unit = to_crore_if_money(fields["value"], unit)
    value_low, _ = to_crore_if_money(fields["value_low"], unit)
    value_high, _ = to_crore_if_money(fields["value_high"], unit)
    if stored_unit == "":
        stored_unit = None
    return {"value": value, "value_low": value_low, "value_high": value_high,
            "unit": stored_unit, "precision": stored_precision(precision, unit)}


def is_chart_value(quote: str, value: float | None, page_text: str) -> bool:
    # code writes a chart value beside its period, like "Q1FY26: 60.1%". That is short, but it is a whole cell of the
    # page and names its period; a number alone names nothing
    if heading_beside(value, quote) == "":
        return False
    for line in page_text.splitlines():
        for cell in line.split("|"):
            if squash(cell) == squash(quote):
                return True
    return False


def check_citation(session, toolbox: dict, fields: dict) -> str:
    document = own_document(session, toolbox, fields["document_id"])
    if document is None:
        return f"Document {fields['document_id']} is not one of {toolbox['company']}'s documents."
    page = session.exec(select(Page).where(Page.document_id == fields["document_id"],
                                           Page.page_number == fields["page"])).first()
    if page is None:
        return f"Document {fields['document_id']} has no page {fields['page']}."
    page_text = page.tables_md
    if not page_text:
        page_text = page.text
    # only a hint for the retry: the quote is still checked against the page like any other
    rows = rows_to_copy(page.tables_md, page.text, fields.get("value"))
    row_hint = ""
    if rows:
        row_hint = " Lines on this page with that value: " + " / ".join(rows) + " Copy one of them exactly."
    too_short = len(fields["quote"].split()) < QUOTE_MIN_WORDS
    if too_short and not is_chart_value(fields["quote"], fields.get("value"), page_text):
        return f"The quote is too short. Copy at least {QUOTE_MIN_WORDS} words from the page.{row_hint}"
    if not quote_on_page(fields["quote"], [page.text, page.tables_md]):
        if row_hint:
            return f"The quote is not on page {fields['page']}.{row_hint}"
        hint = closest_passage(fields["quote"], page_text)
        return (f"The quote is not on page {fields['page']}. Closest text on the page: \"{hint}\". "
                "Copy the words exactly.")
    return ""


def check_money_unit(session, fields: dict) -> str:
    # agents wrote "crore" out of habit for a page in million, which makes the figure ten times too big
    if not fields["unit"]:
        return ""
    claimed = normalise.money_scale(fields["unit"])
    if claimed is None or normalise.names_scale(fields["quote"], claimed):
        return ""
    page = session.exec(select(Page).where(Page.document_id == fields["document_id"],
                                           Page.page_number == fields["page"])).first()
    stated = normalise.stated_money_scales(f"{page.text}\n{page.tables_md}")
    if len(stated) != 1 or claimed in stated:
        return ""
    printed = ", ".join(stated.values())
    return (f"the page gives money as '{printed}', not in {fields['unit']}. Use the unit of the page. If the figure "
            "is not money, say what it counts, for example 'lakh units'.")


def rows_to_copy(table: str, text: str, value) -> list[str]:
    rows = lines_with_value(table, value)
    for row in rows:
        if len(row.split()) < QUOTE_MIN_WORDS:
            # a chart value alone on its line is too short to quote, so it is shown with the lines around it
            return lines_with_value(text, value)
    if not rows:
        return lines_with_value(text, value)
    return rows


def lines_with_value(text: str, value) -> list[str]:
    # a model that paraphrases a table row keeps failing on the same quote; showing it the row that holds
    # its own value lets it copy the row. At most three lines, so a common number cannot flood the reply.
    try:
        wanted = abs(float(value))
    except (TypeError, ValueError):
        return []
    rows = []
    lines = text.splitlines()
    for number, line in enumerate(lines):
        for written in re.findall(r"\d[\d,]*(?:\.\d+)?", line):
            if float(written.replace(",", "")) == wanted:
                if len(line.split()) < QUOTE_MIN_WORDS:
                    line = " ".join(lines[max(0, number - 2):number + 3])
                rows.append(" ".join(line.split())[:300])
                break
        if len(rows) == 3:
            break
    return rows


def row_on_page(session, toolbox: dict, fields: dict) -> str | None:
    # the first line of the cited page that prints the value. The quote must have the value too: only its words may be off
    if fields["value"] is None or precision_in_quote(fields["value"], fields["quote"]) is None:
        return None
    page = session.exec(select(Page).where(Page.document_id == fields["document_id"],
                                           Page.page_number == fields["page"])).first()
    if page is None or own_document(session, toolbox, fields["document_id"]) is None:
        return None
    for row in rows_to_copy(page.tables_md, page.text, fields["value"]):
        if precision_in_quote(fields["value"], row) is not None:
            return row
    return None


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


def heading_beside(value: float | None, quote: str) -> str:
    # on a slide, code has written each chart value beside its period: "FY25: 65.3% | FY26: 61.2%"
    if value is None:
        return ""
    headings = []
    for part in quote.split("|"):
        heading, colon, figures = part.partition(":")
        if colon == "":
            heading, figures = "", part
        if precision_in_quote(value, figures) is None:
            continue
        # a sentence can have a colon too
        if re.search("[A-Za-z]{2}", figures):
            heading = ""
        headings.append(heading.strip())
    if len(headings) != 1:
        return ""
    return headings[0]


def check_printed_period(printed: str | None, value: float | None, quote: str, period: str, fy_end: str) -> str:
    # a results table has quarter, half-year and full-year columns side by side, and the quote does not show which one
    # a value stands in. Only a heading that clearly names another period is refused, the rest is for the verifier
    for heading in [printed, heading_beside(value, quote)]:
        if not heading:
            continue
        named = normalise.periods_in_heading(str(heading), fy_end)
        if not named or period in named:
            continue
        return (f"'{heading}' is {' or '.join(named)}, not {period}. Look at the headings again and give the value "
                f"printed for {period}, with the heading over it.")
    return ""


def missing_fields(kind: str, fields: dict) -> list[str]:
    missing = []
    for name in REQUIRED_FIELDS[kind]:
        if fields[name] in [None, ""]:
            missing.append(name)
    return missing


def parse_numbers(fields: dict) -> bool:
    try:
        for name in ["value", "value_low", "value_high"]:
            if fields[name] is not None:
                fields[name] = float(str(fields[name]).replace(",", ""))
    except ValueError:
        return False
    return True


def checked_claim(toolbox: dict, kind: str, statement: str, metric_label: str, period: str, basis: str,
                  fields: dict) -> tuple[Claim | None, str]:
    # every check a new claim must pass; returns the claim, not yet saved, or the reason it was rejected
    if kind not in CLAIM_KINDS:
        return None, f"kind must be one of {', '.join(CLAIM_KINDS)}."
    missing = missing_fields(kind, fields)
    if missing:
        return None, f"a {kind} claim needs {', '.join(missing)}."
    if not parse_numbers(fields):
        return None, "values must be plain numbers."
    fy_end = company_fy_end(toolbox["company"])
    normal_period = normalise.to_period(period, fy_end)
    if normal_period is None:
        return None, f"could not understand the period '{period}'. Use a form like FY27Q2."

    precision = None
    if kind != "not_disclosed":
        with db.get_session() as session:
            reason = check_citation(session, toolbox, fields)
            if not reason and kind in FIGURE_KINDS:
                reason = check_money_unit(session, fields)
        if reason:
            return None, reason
        reason, precision = check_values(kind, fields)
        if not reason and kind in FIGURE_KINDS:
            reason = check_printed_period(fields.get("printed_period"), fields["value"], fields["quote"],
                                          normal_period, fy_end)
        if reason:
            return None, reason
    quote_text = fields["quote"]
    if quote_text is None:
        quote_text = ""
    missing = unsupported_statement_numbers(statement, quote_text, fields["value"])
    if missing:
        return None, (f"the statement has numbers that are not in the quote ({', '.join(missing)}). "
                      "Only state figures the quote shows.")
    stored = stored_figures(fields, precision)
    where = (fields["document_id"], fields["page"])
    claim = Claim(run_id=toolbox["run_id"], company=toolbox["company"], round=toolbox["round"], kind=kind,
                  statement=statement, metric_label=metric_label, value=stored["value"], value_low=stored["value_low"],
                  value_high=stored["value_high"], label=fields["label"], unit=stored["unit"],
                  precision=stored["precision"], period=normal_period, basis=normalise.to_basis(basis),
                  document_id=fields["document_id"], page=fields["page"], quote=fields["quote"],
                  quote_found=kind != "not_disclosed", found_with=toolbox["seen"].get(where))
    return claim, ""


def save_claim(claim: Claim) -> int:
    with db.get_session() as session:
        session.add(claim)
        session.commit()
        return claim.id


def write_claim(toolbox: dict, kind: str, statement: str, metric_label: str, period: str, basis: str = "",
                printed_period: str | None = None, document_id: int | None = None, page: int | None = None,
                quote: str | None = None, value: float | None = None, value_low: float | None = None,
                value_high: float | None = None, unit: str | None = None, label: str | None = None) -> str:
    fields = {"document_id": document_id, "page": page, "quote": quote, "value": value, "value_low": value_low,
              "value_high": value_high, "unit": unit, "label": label, "printed_period": printed_period}
    # a figure saved as a quote was never checked as a number and could not be used in the answer (ultratech price)
    if kind == "quote" and value is not None and unit:
        kind = "numeric"
    if kind == "not_disclosed":
        not_looked = places_not_looked(toolbox, period)
        if not_looked:
            return (f"Rejected: you cannot say it is not disclosed yet, because you have not searched or read "
                    f"{', '.join(not_looked)}. Look there first, or leave it out if reading is closed.")
    claim, reason = checked_claim(toolbox, kind, statement, metric_label, period, basis, fields)
    if claim is None:
        return f"Rejected: {reason}"
    earlier = same_figure_saved(claim)
    if earlier is not None:
        return f"Not saved: this figure is already claim {earlier} (same period, basis, value and page)."
    return f"Claim {save_claim(claim)} saved, waiting for verification."


def places_not_looked(toolbox: dict, period: str) -> list[str]:
    # agents used to write "not disclosed" after reading closed, for filings they had never opened
    period = documents_period(toolbox, period)
    missing = []
    with db.get_session() as session:
        for doc_type in ["results", "presentation"]:
            document = session.exec(select(Document).where(Document.company == toolbox["company"],
                                                           Document.doc_type == doc_type,
                                                           Document.period == period)).first()
            if document is None or was_looked_at(toolbox, document):
                continue
            missing.append(f"the {period} {doc_type}")
    return missing


def was_looked_at(toolbox: dict, document: Document) -> bool:
    for doc_type, period in toolbox["searched"]:
        if (not doc_type or doc_type == document.doc_type) and (not period or period == document.period):
            return True
    for document_id, _ in toolbox["pages_read"]:
        if document_id == document.id:
            return True
    return False


def same_figure_saved(claim: Claim) -> int | None:
    # a later round often saves the same figure again under a new label; each copy becomes another
    # question for the verifier, which then runs out of calls before the questions that matter
    if claim.kind != "numeric":
        return None
    with db.get_session() as session:
        earlier = session.exec(select(Claim).where(
            Claim.run_id == claim.run_id, Claim.company == claim.company, Claim.kind == "numeric",
            Claim.period == claim.period, Claim.basis == claim.basis, Claim.value == claim.value,
            Claim.document_id == claim.document_id, Claim.page == claim.page)).first()
    if earlier is None:
        return None
    return earlier.id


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
    if reason_a:
        return f"Not calculated: {reason_a}"
    if reason_b:
        return f"Not calculated: {reason_b}"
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


def computed_result(toolbox: dict, code: str, inputs: dict) -> tuple[float | None, str]:
    # runs the code in the sandbox; returns the result and its output, or no result and the reason
    if not isinstance(inputs, dict):
        return None, "Not run: inputs must map names to references, like {\"q2\": \"claim 12\"}."
    numbers = typed_numbers(code)
    if numbers is None:
        return None, "Not run: the code has a syntax error."
    if numbers:
        return None, f"Not run: pass numbers through inputs, not in the code (found {', '.join(numbers)})."
    values = {}
    with db.get_session() as session:
        for name, reference in inputs.items():
            value, reason = input_value(session, toolbox, str(reference))
            if reason:
                return None, f"Not run: {reason}"
            values[name] = value
    outcome = sandbox.run_python(code, values)
    if not outcome["ok"]:
        return None, f"The code failed: {outcome['error']}\n{outcome['stdout']}"
    result = outcome["result"]
    if isinstance(result, bool) or not isinstance(result, int | float) or not math.isfinite(result):
        return None, f"Output:\n{outcome['stdout']}\nresult = {result!r}. Set result to one number to save it."
    return result, outcome["stdout"]


def run_python(toolbox: dict, code: str, inputs: dict, statement: str, metric_label: str, period: str,
               unit: str = "", basis: str = "") -> str:
    result, output = computed_result(toolbox, code, inputs)
    if result is None:
        return output
    stored_unit = unit
    if stored_unit == "":
        stored_unit = None
    normal_period = normalise.to_period(period, company_fy_end(toolbox["company"]))
    if normal_period is None:
        normal_period = period
    claim = Claim(run_id=toolbox["run_id"], company=toolbox["company"], round=toolbox["round"], kind="numeric",
                  statement=statement, metric_label=metric_label, value=result, unit=stored_unit, period=normal_period,
                  basis=normalise.to_basis(basis), source="computed", code=f"# inputs: {json.dumps(inputs)}\n{code}")
    return f"result = {result}. Saved as computed claim {save_claim(claim)}.\n{output}"


def add_lead(toolbox: dict, description: str, where_to_look: str) -> str:
    with db.get_session() as session:
        run = session.get(Run, toolbox["run_id"])
        if run is None:
            return f"Run {toolbox['run_id']} not found."
        lead = {"company": toolbox["company"], "description": description, "where_to_look": where_to_look,
                "round": toolbox["round"], "status": "open"}
        run.leads = run.leads + [lead]
        session.add(run)
        session.commit()
    return "Lead saved."


def claim_to_retry(toolbox: dict, claim_id) -> tuple[Claim | None, str]:
    try:
        claim_id = int(claim_id)
    except (TypeError, ValueError):
        return None, "claim_id must be a claim number."
    # the list is set by code, so only this company's disagreed claims can be changed
    if claim_id not in toolbox["retry_ids"]:
        return None, f"claim {claim_id} is not one of the claims to recheck."
    with db.get_session() as session:
        claim = session.get(Claim, claim_id)
    if claim.status != "disagreed":
        return None, f"claim {claim_id} was already revised or kept."
    return claim, ""


def close_retried(claim_id: int, status: str, note: str) -> None:
    with db.get_session() as session:
        claim = session.get(Claim, claim_id)
        claim.status = status
        claim.retries += 1
        if claim.verifier_note:
            note = f"{claim.verifier_note}; {note}"
        claim.verifier_note = note
        session.add(claim)
        session.commit()


def same_reading(old: Claim, new: Claim) -> bool:
    old_reading = (old.kind, old.value, old.value_low, old.value_high, old.label)
    new_reading = (new.kind, new.value, new.value_low, new.value_high, new.label)
    return old_reading == new_reading


def revise_claim(toolbox: dict, claim_id: int, kind: str, statement: str, printed_period: str | None = None,
                 document_id: int | None = None, page: int | None = None, quote: str | None = None,
                 value: float | None = None, value_low: float | None = None, value_high: float | None = None,
                 unit: str | None = None, label: str | None = None) -> str:
    old, reason = claim_to_retry(toolbox, claim_id)
    if old is None:
        return f"Not revised: {reason}"
    if old.source != "pdf":
        return f"Not revised: claim {old.id} is computed. Use recompute_claim."
    fields = {"document_id": document_id, "page": page, "quote": quote, "value": value, "value_low": value_low,
              "value_high": value_high, "unit": unit, "label": label, "printed_period": printed_period}
    basis = old.basis
    if basis is None:
        basis = ""
    # metric, period and basis are copied, so the revision answers the same question as the claim it replaces
    claim, reason = checked_claim(toolbox, kind, statement, old.metric_label, old.period, basis, fields)
    if claim is None:
        return f"Not revised: {reason}"
    if same_reading(old, claim):
        return f"Not revised: this is the same reading as claim {old.id}. If it is right, use keep_claim."
    claim.replaces = old.id
    claim.retries = 1
    new_id = save_claim(claim)
    close_retried(old.id, "superseded", f"replaced by claim {new_id}")
    toolbox["revised"][old.id] = new_id
    return f"Claim {new_id} saved in place of claim {old.id}, waiting for verification."


def recompute_claim(toolbox: dict, claim_id: int, code: str, inputs: dict, statement: str) -> str:
    old, reason = claim_to_retry(toolbox, claim_id)
    if old is None:
        return f"Not recomputed: {reason}"
    if old.source != "computed":
        return f"Not recomputed: claim {old.id} was read from a page. Use revise_claim."
    # a disagreed or replaced claim is not a usable input, so the new result must use the corrected inputs
    result, output = computed_result(toolbox, code, inputs)
    if result is None:
        return output
    claim = Claim(run_id=toolbox["run_id"], company=toolbox["company"], round=toolbox["round"], kind="numeric",
                  statement=statement, metric_label=old.metric_label, value=result, unit=old.unit,
                  period=old.period, basis=old.basis, source="computed", code=f"# inputs: {json.dumps(inputs)}\n{code}", replaces=old.id, retries=1)
    new_id = save_claim(claim)
    close_retried(old.id, "superseded", f"replaced by claim {new_id}")
    toolbox["revised"][old.id] = new_id
    return f"result = {result}. Saved as computed claim {new_id} in place of claim {old.id}.\n{output}"


def keep_claim(toolbox: dict, claim_id: int, reason: str) -> str:
    old, problem = claim_to_retry(toolbox, claim_id)
    if old is None:
        return f"Not kept: {problem}"
    # the reason may end up in the report, where every figure must come from a claim
    if re.search(r"\d", without_labels(reason)):
        return "Not kept: keep numbers out of the reason; the figures are already in the claim."
    close_retried(old.id, "disputed", f"kept by the investigator: {reason}")
    toolbox["kept"].append(old.id)
    return f"Claim {old.id} kept. It will be reported as disputed, with both readings."


def answer(toolbox: dict, question: int, found: bool, value: float | None = None, value_low: float | None = None,
           value_high: float | None = None, label: str | None = None, unit: str | None = None,
           document_id: int | None = None, page: int | None = None, quote: str | None = None,
           printed_period: str | None = None) -> str:
    # the verifier's answers go through the same checks as claims, but are kept in its toolbox, not saved
    try:
        question = int(question)
    except (TypeError, ValueError):
        return "Not saved: question must be a question number."
    form = toolbox["questions"].get(question)
    if form is None:
        return f"Not saved: there is no question {question}."
    if not isinstance(found, bool):
        return "Not saved: found must be true or false."
    if not found:
        toolbox["answers"][question] = {"found": False}
        return f"Answer to question {question} saved: not found."
    fields = {"document_id": document_id, "page": page, "quote": quote, "value": value,
              "value_low": value_low, "value_high": value_high, "unit": unit, "label": label}
    # the verifier's model writes the word None into the fields it leaves out
    for name, given in fields.items():
        if str(given).strip().lower() == "none":
            fields[name] = None
    # "21 to 21" is one figure; compared as a range, it disputed figures that were right
    if fields["value_low"] is not None and fields["value_low"] == fields["value_high"]:
        fields["value"] = fields["value_low"]
        fields["value_low"] = None
        fields["value_high"] = None
    if form == "label":
        kind = "categorical"
    elif fields["value_low"] is not None or fields["value_high"] is not None:
        kind = "range"
    else:
        kind = "numeric"
    missing = missing_fields(kind, fields)
    if missing:
        return f"Not saved: this answer needs {', '.join(missing)}."
    if not parse_numbers(fields):
        return "Not saved: values must be plain numbers."
    with db.get_session() as session:
        reason = check_citation(session, toolbox, fields)
        if reason:
            # this quote is not kept, it only shows that the value is on the page. When it is miscopied, code looks
            # for the value itself: figures the verifier had read correctly were lost over the wording
            row = row_on_page(session, toolbox, fields)
            if row is not None:
                fields["quote"] = row
                reason = ""
        if not reason and kind in FIGURE_KINDS:
            reason = check_money_unit(session, fields)
    if reason:
        return f"Not saved: {reason}"
    reason, precision = check_values(kind, fields)
    period = toolbox["question_periods"].get(question)
    if not reason and period and kind in FIGURE_KINDS:
        reason = check_printed_period(printed_period, fields["value"], fields["quote"], period,
                                      company_fy_end(toolbox["company"]))
    if reason:
        return f"Not saved: {reason}"
    stored = stored_figures(fields, precision)
    toolbox["answers"][question] = {"found": True, "kind": kind, "value": stored["value"],
                                    "value_low": stored["value_low"], "value_high": stored["value_high"],
                                    "label": fields["label"], "unit": stored["unit"], "precision": stored["precision"],
                                    "document_id": document_id, "page": page, "printed_period": printed_period}
    return f"Answer to question {question} saved."


MONTH = (r"(january|february|march|april|may|june|july|august|september|october|november|december"
         r"|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\b\.?")


PERIOD_PART = r"([1-4]Q|Q[1-4]|H[12]|9M|M9)"
# 1901.53, "Rs 1950" and "2013 crore" are figures, so only a bare year counts as a label
YEAR = (r"(?<![\d.,\u20b9])(?<!\u20b9 )(?<!\bRs )(?<!\bRs\. )(?<!\bRs\.)(19|20)\d{2}(?!\d|[.,]\d)"
        r"(?!\s*(%|crore|cr\b|crs\b|lakh|million|mn\b|billion|bn\b|tonne|mt\b|beds|per\s?cent))")
FY_LABEL = r"\b" + PERIOD_PART + r"?\s?FY\s?['\u2019]?\d{2,4}([-\u2013/]\d{2,4})?(\s?" + PERIOD_PART + r")?\b"


def without_periods(text: str) -> str:
    text = re.sub(FY_LABEL, " ", text)
    # a lone "9M" could be 9 million, so it only counts as a label next to FY (handled above)
    return re.sub(r"\b([1-4]Q|Q[1-4]|H[12])\b", " ", text)


def without_labels(text: str) -> str:
    # claim ids, period labels (Q2 FY27, Q2FY27, FY2026-27), dates and years are not figures
    text = re.sub(r"\bclaims?\s+\d+(\s*(,|and|&|to|-|\u2013)\s*\d+)*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b" + MONTH + r"\s+\d{1,2}(st|nd|rd|th)?\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d{1,2}(st|nd|rd|th)?\s+" + MONTH, " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d{1,2}[./-]\d{1,2}[./-](19|20)\d{2}\b", " ", text)
    text = re.sub(r"\b(19|20)\d{2}\s*[-\u2013/]\s*\d{2,4}\b", " ", text)
    text = without_periods(text)
    return re.sub(YEAR, " ", text, flags=re.IGNORECASE)


def unanswered_questions(toolbox: dict) -> list[int]:
    numbers = []
    for number in sorted(toolbox["questions"]):
        if number not in toolbox["answers"]:
            numbers.append(number)
    return numbers


def settled_figures(session, run_id: int, company: str, verified_only: bool) -> list[tuple]:
    settled = []
    for claim in session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.status != "superseded")).all():
        if claim.kind not in ["numeric", "not_disclosed"]:
            continue
        if verified_only and claim.status != "verified":
            continue
        settled.append((normalise.input_of(claim.metric_label), claim.period))
    return settled


def open_figures(run_id: int, companies: list[str], verified_only: bool = False) -> list[str]:
    # code knows which figures a volume or price answer is worked out from, so it can name the ones still open
    missing = []
    with db.get_session() as session:
        run = session.get(Run, run_id)
        if run is None or run.config.get("question_type") != "B":
            return []
        for company in companies:
            document = session.exec(select(Document).where(Document.company == company)).first()
            if document is None or document.sector not in config.SECTOR_FORMULAS:
                continue
            settled = settled_figures(session, run_id, company, verified_only)
            for item, description in config.SECTOR_FORMULAS[document.sector]["inputs"].items():
                for period in run.periods:
                    if (item, period) not in settled:
                        missing.append(f"{company} {period}: {description}")
    return missing


def unsettled_text(toolbox: dict) -> str:
    # readers often stopped without a needed figure, and without saying that it is not disclosed
    if toolbox["role"] != "investigator":
        return ""
    missing = open_figures(toolbox["run_id"], toolbox["companies"])
    if not missing:
        return ""
    return ("Nothing is saved yet for " + "; ".join(missing) + ". Save each one that a page you read prints for that "
            "quarter itself, and a not_disclosed claim naming each one that the filings do not give.")


def finish(toolbox: dict, summary: str) -> str:
    # figures belong in claims, so the summary may only point to them ("claim 3") and name periods;
    # the verifier's summary is never used, so it has no such rule
    if toolbox["role"] != "verifier" and re.search(r"\d", without_labels(summary)):
        return "Not finished: keep numbers out of the summary and refer to claims instead, like 'see claim 3'."
    # in v1 verifiers often finished with questions left open, so a value they had read was never recorded;
    # refused once, so an agent that keeps calling finish still ends
    open_questions = []
    if toolbox["role"] == "verifier":
        open_questions = unanswered_questions(toolbox)
    if open_questions and not toolbox["finish_refused"]:
        toolbox["finish_refused"] = True
        numbers = []
        for number in open_questions:
            numbers.append(str(number))
        return (f"Not finished: questions {', '.join(numbers)} have no answer. Answer each one with answer, using "
                "found false if you did not find it, then call finish.")
    unsettled = ""
    if toolbox["calls_left"] > 0 and not toolbox["closing"] and not toolbox["finish_refused"]:
        unsettled = unsettled_text(toolbox)
    if unsettled:
        toolbox["finish_refused"] = True
        return f"Not finished: {unsettled} Then call finish."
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
    "revise_claim": revise_claim,
    "recompute_claim": recompute_claim,
    "keep_claim": keep_claim,
    "answer": answer,
    "finish": finish,
}


def is_done(toolbox: dict) -> bool:
    return toolbox["finished"] or toolbox["calls_left"] <= 0


def pages_read_text(toolbox: dict) -> str:
    pages = []
    for document_id, page in toolbox["pages_read"]:
        pages.append(f"doc {document_id} page {page}")
    if not pages:
        return "none"
    return ", ".join(pages)


def reopens_a_page(toolbox: dict, name: str, args: dict | None) -> bool:
    # older results get shortened, so an agent must be able to look again at what it is saving from
    if name != "read_page" or not isinstance(args, dict):
        return False
    where = (args.get("document_id"), args.get("page"))
    if where in toolbox["pages_read"]:
        return True
    # a smaller verifier often finds the right page with its last search; without this it could not open it
    # and the claim stayed unconfirmed. Only pages its own search returned, so reading stays closed otherwise.
    return toolbox["role"] == "verifier" and toolbox["seen"].get(where) == "search_pages"


def verifier_must_search(toolbox: dict, name: str, args: dict | None) -> bool:
    # the small verifier read cover pages one by one until its reading ran out, never reaching the results
    # page (fortis), so it may open only pages its own search returned, the pages next to them, or pages it read
    if toolbox["role"] != "verifier" or name != "read_page" or not isinstance(args, dict):
        return False
    document_id = args.get("document_id")
    page = args.get("page")
    if (document_id, page) in toolbox["pages_read"]:
        return False
    if isinstance(page, bool) or not isinstance(page, (int, float)):
        return True
    for (seen_document, seen_page), found_with in toolbox["seen"].items():
        if found_with == "search_pages" and seen_document == document_id and abs(seen_page - page) <= 1:
            return False
    return True


def run_tool(toolbox: dict, name: str, args: dict | str) -> str:
    if toolbox["finished"]:
        return "The investigation is finished. No more tool calls."
    # finish is free, so an agent that ran out of budget can still end with a summary; the verifier can
    # also still record answers for pages it has already read
    out_of_budget = toolbox["calls_left"] <= 0
    if out_of_budget and name not in ("finish", "answer"):
        return "Budget used up. No more tool calls. Call finish now."
    if isinstance(args, str):
        try:
            if args == "":
                args = "{}"
            args = json.loads(args)
        except json.JSONDecodeError:
            args = None
    saved, save_tool = SAVING[toolbox["role"]]
    # refusing a read costs nothing, so a turn of several reads cannot eat the calls kept for claims
    reading_closed = toolbox["calls_left"] <= toolbox["writing_reserve"]
    if name in READING_TOOLS and reading_closed and not reopens_a_page(toolbox, name, args):
        also = ""
        if toolbox["role"] == "verifier":
            also = " or a page your search returned"
        return (f"Reading new pages is closed: the rest of the budget is for saving {saved}. You can still open "
                f"a page you already read with read_page ({pages_read_text(toolbox)}){also}. Use {save_tool}, "
                f"then call finish.\n(tool calls left: {toolbox['calls_left']})")
    if verifier_must_search(toolbox, name, args):
        return ("Search first: you can open only a page your search_pages returned, the page just before or after "
                "one, or a page you already read. Search for the line's name and period, then open a page from "
                f"the results.\n(tool calls left: {toolbox['calls_left']})")
    if name != "finish" and not out_of_budget:
        toolbox["calls_left"] -= 1
    if name not in TOOLS or name not in toolbox["allowed"]:
        result = f"Unknown tool {name}."
    elif not isinstance(args, dict):
        result = f"The arguments for {name} were not a valid JSON object."
    else:
        try:
            result = TOOLS[name](toolbox, **args)
        # a wrong type, like null for the basis or a list for the page
        except (TypeError, AttributeError, ProgrammingError) as error:
            result = f"Bad arguments for {name}: {error}"
    # a refused claim costs nothing, so a badly copied quote can be fixed; an agent that only gets refusals is
    # still stopped, because turns that use no call are limited
    if result.startswith("Rejected") and not out_of_budget:
        toolbox["calls_left"] += 1
    left = toolbox["calls_left"]
    if left == toolbox["writing_reserve"] and not toolbox["finished"]:
        unsettled = unsettled_text(toolbox)
        if unsettled:
            unsettled = " " + unsettled
        return (f"{result}\n(tool calls left: {left}. Reading new pages is now closed; pages you already read "
                f"can still be opened again. Save your {saved}, then call finish.{unsettled})")
    if 0 < left <= LOW_BUDGET and not toolbox["finished"]:
        return f"{result}\n(tool calls left: {left}. Save your remaining {saved} now, then call finish.)"
    return f"{result}\n(tool calls left: {left})"
