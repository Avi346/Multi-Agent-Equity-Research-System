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

    first_page = toc[0][2]
    top_level = toc[0][0]
    for level, _, page in toc:
        first_page = min(first_page, page)
        top_level = min(top_level, level)
    if first_page > 1:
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
    for page in range(1, last_page + 1):
        if page not in covered:
            return False
    return True


def save_tree(session, document: Document, ranges: list[tuple]) -> list[TreeNode]:
    nodes = []
    parents = []
    for level, title, start, end in ranges:
        while parents and parents[-1].level >= level:
            parents.pop()
        parent_id = None
        if parents:
            parent_id = parents[-1].id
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
        count = 0
        for line in page.text.splitlines():
            if is_contents_line(line):
                count += 1
        if count >= 8:
            found.append(page)
    return found[:3]


def read_contents(pages: list[Page]) -> list[tuple]:
    if not pages:
        return []

    parts = []
    for page in pages:
        parts.append(f"--- page {page.page_number} ---\n{page.tables_md}")
    text = "\n\n".join(parts)
    messages = [{"role": "user", "content": CONTENTS_PROMPT + "\n\n" + text}]
    provider, model = config.SMALL_MODEL
    settings = {"reasoning_effort": "low", "max_completion_tokens": 8000}
    reply = llm.call_llm(provider, model, messages, agent="contents", extra_body=settings)

    content = reply["content"]
    if content is None:
        content = ""
    match = re.search(r"\{.*\}", content, re.DOTALL)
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
        title = entry.get("title")
        page = entry.get("page")
        level = entry.get("level")
        if isinstance(title, str) and title.strip() and isinstance(page, int) and level in (1, 2):
            toc.append((level, " ".join(title.split()), page))
    return toc


def squash(text: str) -> str:
    text = text.lower().replace("&", "and")
    return re.sub(r"[^a-z0-9]", "", text)


def title_on_page(title: str, page: int, texts: dict[int, str]) -> bool:
    title = squash(title)
    if len(title) < 3:
        return False
    return title in texts.get(page, "")


def shifts_to_try() -> list[int]:
    # smallest shift first, so a tie keeps the smaller shift
    shifts = [0]
    for size in range(1, 31):
        if size <= 5:
            shifts.append(-size)
        shifts.append(size)
    return shifts


def count_on_page(entries: list[tuple], texts: dict[int, str], per_page: int, shift: int) -> int:
    count = 0
    for _, title, page in entries:
        if title_on_page(title, page // per_page + shift, texts):
            count += 1
    return count


def pdf_page_of(entry: tuple) -> int:
    return entry[2]


def match_contents(entries: list[tuple], pages: list[Page]) -> list[tuple]:
    texts = {}
    for page in pages:
        texts[page.page_number] = squash(page.text)

    # printed page numbers skip the covers, and a pdf of two-page spreads has two printed pages per pdf page
    best_per_page = 1
    best_shift = 0
    best_count = -1
    for per_page in (1, 2):
        for shift in shifts_to_try():
            count = count_on_page(entries, texts, per_page, shift)
            if count > best_count:
                best_per_page = per_page
                best_shift = shift
                best_count = count

    matched = []
    for level, title, page in entries:
        pdf_page = page // best_per_page + best_shift
        if title_on_page(title, pdf_page, texts):
            matched.append((level, title, pdf_page))

    if len(matched) < 3:
        return []
    return sorted(matched, key=pdf_page_of)


def page_lines(page: Page) -> list[str]:
    lines = []
    for line in page.text.splitlines():
        line = line.strip()
        if line:
            lines.append(line)
    return lines


def repeated_lines(pages: list[Page]) -> set[str]:
    # lines on most pages are headers or footers, like the company name
    if len(pages) < 3:
        return set()
    counts = Counter()
    for page in pages:
        lines_on_page = set()
        for line in page_lines(page):
            lines_on_page.add(squash(line))
        counts.update(lines_on_page)

    repeated = set()
    for line, count in counts.items():
        if count > len(pages) / 2:
            repeated.add(line)
    return repeated


def without_repeated(page: Page, repeated: set[str]) -> str:
    kept = []
    for line in page_lines(page):
        if squash(line) not in repeated:
            kept.append(line)
    return " ".join(kept)


def page_previews(pages: list[Page]) -> list[str]:
    repeated = repeated_lines(pages)
    previews = []
    for page in pages:
        text = re.sub(r"[|#*]|-{3,}", " ", without_repeated(page, repeated))
        text = " ".join(text.split())
        if not text:
            text = "(empty page)"
        previews.append(text[:PREVIEW_CHARS])
    return previews


def blocks_toc(pages: list[Page]) -> list[tuple]:
    previews = page_previews(pages)
    toc = []
    if len(pages) <= FLAT_MAX_PAGES:
        for page, preview in zip(pages, previews):
            toc.append((1, preview, page.page_number))
        return toc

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
    provider, model = config.SMALL_MODEL
    settings = {"reasoning_effort": "low", "max_completion_tokens": 2000}
    reply = llm.call_llm(provider, model, messages, agent="summary", extra_body=settings)
    content = reply["content"]
    if content is None:
        content = ""
    summary = " ".join(content.replace("*", "").split())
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
