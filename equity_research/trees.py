import json
import re
from collections import Counter

from sqlmodel import select

from equity_research import config, db, llm
from equity_research.db import Document, Page, TreeNode
from equity_research.pdf_text import open_pdf

PREVIEW_CHARS = 150
FLAT_MAX_PAGES = 30
BLOCK_PAGES = 10
SUMMARY_PAGES = 6
SUMMARY_PAGE_CHARS = 1000
SUMMARY_MAX_CHARS = 400

SUMMARY_PROMPT = """Below are pages sampled from one section of a company filing.
In under 40 words, say what the section covers: its topics, statements and tables.
Start with the topic, not with "This section". Do not include any numbers or figures."""

CONTENTS_PROMPT = """Below is text from the first pages of a company annual report.
If it contains a table of contents, list every entry with its printed page number.
Use level 1 for section groups (like "Statutory Reports") and level 2 for the items under them; if there are no groups, use level 1 for all.
Answer only with JSON: {"entries": [{"title": "Directors' Report", "page": 14, "level": 1}]}
If there is no table of contents, answer {"entries": []}."""


def bookmarks_toc(document: Document) -> list[tuple]:
    with open_pdf(config.ROOT_DIR / document.path) as pdf:
        last_page = len(pdf)
        bookmarks = pdf.get_toc()

    toc = []
    for level, title, page in bookmarks:
        title = " ".join(title.split())
        if page < 1 or page > last_page:
            continue
        if title.lower().endswith(".pdf") or title.lower().startswith("untitled"):
            continue
        toc.append((level, title, page))

    if len(toc) < 3:
        return []
    return toc


def section_ranges(toc: list[tuple], last_page: int) -> list[tuple]:
    if not toc:
        return []

    first_page = min(page for _, _, page in toc)
    if first_page > 1:
        top_level = min(level for level, _, _ in toc)
        toc = [(top_level, f"Pages 1-{first_page - 1}", 1)] + toc

    ranges = []
    for i, (level, title, start) in enumerate(toc):
        end = last_page
        for next_level, _, next_start in toc[i + 1:]:
            if next_level <= level and next_start > start:
                end = next_start - 1
                break
        ranges.append((level, title, start, end))
    return ranges


def covers_all_pages(ranges: list[tuple], last_page: int) -> bool:
    covered = set()
    for _, _, start, end in ranges:
        covered.update(range(start, end + 1))
    return all(page in covered for page in range(1, last_page + 1))


def save_tree(session, document: Document, ranges: list[tuple]) -> list[TreeNode]:
    nodes = []
    parents = []
    for level, title, start, end in ranges:
        while parents and parents[-1].level >= level:
            parents.pop()
        parent_id = parents[-1].id if parents else None
        node = TreeNode(document_id=document.id, parent_id=parent_id, title=title,
                        level=level, page_start=start, page_end=end)
        session.add(node)
        session.flush()
        parents.append(node)
        nodes.append(node)
    return nodes


def is_contents_line(line: str) -> bool:
    # "Directors' Report ...... 14", or just "14" under its title
    return re.fullmatch(r"(.*[A-Za-z].*?[\s.]+)?\d{1,3}", line.strip()) is not None


def find_contents_pages(pages: list[Page]) -> list[Page]:
    found = []
    for page in pages[:15]:
        lines = page.text.splitlines()
        if sum(is_contents_line(line) for line in lines) >= 8:
            found.append(page)
    return found[:3]


def read_contents(pages: list[Page]) -> list[tuple]:
    if not pages:
        return []

    text = "\n\n".join(f"--- page {p.page_number} ---\n{p.tables_md}" for p in pages)
    messages = [{"role": "user", "content": CONTENTS_PROMPT + "\n\n" + text}]
    provider, model = config.SMALL_MODEL
    settings = {"reasoning_effort": "low", "max_completion_tokens": 8000}
    reply = llm.call_llm(provider, model, messages, agent="contents", extra_body=settings)

    match = re.search(r"\{.*\}", reply["content"] or "", re.DOTALL)
    if not match:
        return []
    try:
        entries = json.loads(match.group())["entries"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return []
    if not isinstance(entries, list):
        return []

    toc = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        title, page, level = entry.get("title"), entry.get("page"), entry.get("level")
        if isinstance(title, str) and title.strip() and isinstance(page, int) and level in (1, 2):
            toc.append((level, " ".join(title.split()), page))
    return toc


def squash(text: str) -> str:
    text = text.lower().replace("&", "and")
    return re.sub(r"[^a-z0-9]", "", text)


def match_contents(entries: list[tuple], pages: list[Page]) -> list[tuple]:
    texts = {p.page_number: squash(p.text) for p in pages}

    def on_page(title, page):
        title = squash(title)
        return len(title) >= 3 and title in texts.get(page, "")

    # printed page numbers skip the covers, and a pdf of two-page spreads has two printed pages per pdf page
    best, best_count = None, -1
    for per_page in (1, 2):
        for shift in sorted(range(-5, 31), key=abs):
            count = sum(on_page(title, page // per_page + shift) for _, title, page in entries)
            if count > best_count:
                best, best_count = (per_page, shift), count
    per_page, shift = best

    matched = []
    for level, title, page in entries:
        pdf_page = page // per_page + shift
        if on_page(title, pdf_page):
            matched.append((level, title, pdf_page))

    if len(matched) < 3:
        return []
    return sorted(matched, key=lambda entry: entry[2])


def page_lines(page: Page) -> list[str]:
    return [line.strip() for line in page.text.splitlines() if line.strip()]


def repeated_lines(pages: list[Page]) -> set[str]:
    # lines on most pages are headers or footers, like the company name
    if len(pages) < 3:
        return set()
    counts = Counter()
    for page in pages:
        counts.update({squash(line) for line in page_lines(page)})
    return {line for line, n in counts.items() if n > len(pages) / 2}


def without_repeated(page: Page, repeated: set[str]) -> str:
    return " ".join(line for line in page_lines(page) if squash(line) not in repeated)


def page_previews(pages: list[Page]) -> list[str]:
    repeated = repeated_lines(pages)
    previews = []
    for page in pages:
        text = re.sub(r"[|#*]|-{3,}", " ", without_repeated(page, repeated))
        text = " ".join(text.split())
        previews.append(text[:PREVIEW_CHARS] or "(empty page)")
    return previews


def blocks_toc(pages: list[Page]) -> list[tuple]:
    previews = page_previews(pages)
    if len(pages) <= FLAT_MAX_PAGES:
        return [(1, preview, page.page_number) for page, preview in zip(pages, previews)]

    toc = []
    for i in range(0, len(pages), BLOCK_PAGES):
        block = pages[i:i + BLOCK_PAGES]
        first, last = block[0].page_number, block[-1].page_number
        toc.append((1, f"Pages {first}-{last}", first))
        for page, preview in zip(block, previews[i:i + BLOCK_PAGES]):
            toc.append((2, preview, page.page_number))
    return toc


def choose_tree(document: Document, pages: list[Page]) -> tuple[str, list[tuple]]:
    last_page = len(pages)
    best_method, best_ranges = None, []

    if document.doc_type == "annual_report":
        contents = match_contents(read_contents(find_contents_pages(pages)), pages)
        options = [("bookmarks", bookmarks_toc(document)), ("contents page", contents)]
        for method, toc in options:
            ranges = section_ranges(toc, last_page)
            if ranges and covers_all_pages(ranges, last_page) and len(ranges) > len(best_ranges):
                best_method, best_ranges = method, ranges

    if best_method:
        return best_method, best_ranges
    return "page previews", section_ranges(blocks_toc(pages), last_page)


def build_trees() -> list[str]:
    failed = []
    with db.get_session() as session:
        done = set(session.exec(select(TreeNode.document_id)).all())
        for document in session.exec(select(Document)).all():
            if document.id in done:
                continue
            query = select(Page).where(Page.document_id == document.id).order_by(Page.page_number)
            pages = session.exec(query).all()
            try:
                method, ranges = choose_tree(document, pages)
                nodes = save_tree(session, document, ranges)
                document.tree_method = method
                session.add(document)
                session.commit()
            except (RuntimeError, ValueError, OSError) as error:
                session.rollback()
                failed.append(document.path)
                print(f"{document.path}: failed ({error})")
                continue
            print(f"{document.path}: {len(nodes)} sections from {method}")
    return failed


def has_figures(text: str) -> bool:
    return re.search(r"\d+\.\d|\d{1,3}(,\d{2,3})+|\d\s*%", text) is not None


def summarise_section(text: str) -> str:
    messages = [{"role": "user", "content": SUMMARY_PROMPT + "\n\n" + text}]
    provider, model = config.SUMMARY_MODEL
    no_thinking = {"chat_template_kwargs": {"enable_thinking": False}}
    reply = llm.call_llm(provider, model, messages, agent="summary", extra_body=no_thinking)
    summary = " ".join((reply["content"] or "").replace("*", "").split())
    # summaries are only for finding sections, so a figure in one must never be used as a fact
    if has_figures(summary):
        return ""
    return summary[:SUMMARY_MAX_CHARS]


def sample_pages(start: int, end: int) -> list[int]:
    step = max(1, (end - start + 1) // SUMMARY_PAGES)
    return list(range(start, end + 1, step))[:SUMMARY_PAGES]


def summarise_nodes() -> None:
    with db.get_session() as session:
        documents = session.exec(select(Document).where(Document.num_pages > FLAT_MAX_PAGES)).all()
        for document in documents:
            pages = session.exec(select(Page).where(Page.document_id == document.id)).all()
            repeated = repeated_lines(pages)
            page_text = {}
            for page in pages:
                page_text[page.page_number] = without_repeated(page, repeated)

            query = select(TreeNode).where(TreeNode.document_id == document.id, TreeNode.summary == "")
            done = 0
            for node in session.exec(query).all():
                if node.page_end == node.page_start:
                    continue
                text = ""
                for number in sample_pages(node.page_start, node.page_end):
                    text += f"--- page {number} ---\n" + page_text.get(number, "")[:SUMMARY_PAGE_CHARS] + "\n"
                node.summary = summarise_section(text)
                session.add(node)
                done += 1
            session.commit()
            print(f"{document.path}: {done} sections summarised")
