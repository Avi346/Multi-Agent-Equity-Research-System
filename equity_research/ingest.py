import base64
import csv
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import pymupdf
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.db import Document, Page, TreeNode

NEAR_EMPTY_CHARS = 100
# both gaps are fractions of the word height, so they work for any font size
LINE_GAP = 0.5
CELL_GAP = 0.5
GLUE_GAP = 0.15
OVERLAP = 0.25


def split_words(chars: list[dict]) -> list[tuple[pymupdf.Rect, str]]:
    words = []
    rect, text = None, ""
    for char in chars + [{"c": " ", "bbox": None}]:
        if char["c"].isspace():
            if text:
                words.append((rect, text))
            rect, text = None, ""
        else:
            box = pymupdf.Rect(char["bbox"])
            rect = box if rect is None else rect | box
            text += char["c"]
    return words


def words_by_direction(page: pymupdf.Page) -> dict[tuple, list[tuple]]:
    groups = {}
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            dx, dy = (round(v) for v in line["dir"])
            chars = [char for span in line["spans"] for char in span["chars"]]
            for rect, text in split_words(chars):
                # turn the page so this text reads left to right, top to bottom
                along = [rect.x0 * dx + rect.y0 * dy, rect.x1 * dx + rect.y1 * dy]
                across = [rect.y0 * dx - rect.x0 * dy, rect.y1 * dx - rect.x1 * dy]
                word = (min(along), min(across), max(along), max(across), text)
                groups.setdefault((dx, dy), []).append(word)
    return groups


def group_lines(words: list[tuple]) -> list[list[tuple]]:
    lines = []
    for word in sorted(words, key=lambda w: (w[3], w[0])):
        if lines:
            first = lines[-1][0]
            if abs(word[3] - first[3]) <= LINE_GAP * (first[3] - first[1]):
                lines[-1].append(word)
                continue
        lines.append([word])
    return lines


def is_number(text: str) -> bool:
    return re.fullmatch(r"\(?-?[\d,]*\d(\.\d+)?\)?%?", text) is not None


def line_to_cells(line: list[tuple]) -> str:
    cells = []
    prev = None
    for word in sorted(line):
        height = max(word[3] - word[1], prev[3] - prev[1]) if prev else 0
        gap = word[0] - prev[2] if prev else 0
        # two numbers side by side are always two columns, however close
        both_numbers = prev and is_number(prev[4]) and is_number(word[4])
        joined = cells[-1] + word[4] if prev else ""
        if prev and is_number(joined) and -OVERLAP * height < gap < GLUE_GAP * height:
            # touching pieces are one number the PDF split, like "1" "4.45" for 14.45
            cells[-1] = joined
        elif prev and not both_numbers and gap < CELL_GAP * height:
            cells[-1] += " " + word[4]
        else:
            cells.append(word[4])
        prev = word
    return " | ".join(cells)


def layout_rows(page: pymupdf.Page) -> str:
    groups = words_by_direction(page)
    # the most common direction first, sideways labels and watermarks after
    ordered = sorted(groups.values(), key=len, reverse=True)
    return "\n".join(line_to_cells(line) for words in ordered for line in group_lines(words))


def open_pdf(path) -> pymupdf.Document:
    pdf = pymupdf.open(path)
    # a PDF portfolio is a cover page with the real document attached
    attached = [i for i in range(pdf.embfile_count()) if pdf.embfile_info(i)["filename"].lower().endswith(".pdf")]
    if attached:
        biggest = max(attached, key=lambda i: pdf.embfile_info(i)["size"])
        inner = pymupdf.open(stream=pdf.embfile_get(biggest), filetype="pdf")
        if len(inner) > len(pdf):
            pdf.close()
            return inner
    return pdf


def invisible_share(page: pymupdf.Page) -> float:
    total = hidden = 0
    for span in page.get_texttrace():
        total += len(span["chars"])
        # type 3 is invisible text: the OCR layer a scanner puts over the image
        if span["type"] == 3:
            hidden += len(span["chars"])
    return hidden / total if total else 0.0


def needs_vision(page: pymupdf.Page) -> bool:
    # OCR digits can be wrong yet look valid (1 read as 7), so no scan is trusted
    return len(page.get_text().strip()) < NEAR_EMPTY_CHARS or invisible_share(page) > 0.5


VISION_PROMPT = """Transcribe this page from an Indian company filing exactly as printed.
Write every table as a Markdown table, one row per line, with the column headers (periods, dates, "Audited" etc.) as the header row.
Copy every number exactly: same digits, commas, decimals and brackets. Never calculate or round.
Write normal text as plain lines. Do not add notes or summaries.
If something cannot be read, write [unreadable] in its place."""


def page_image(path: str, page_number: int) -> str:
    with open_pdf(config.ROOT_DIR / path) as pdf:
        png = pdf[page_number - 1].get_pixmap(dpi=150).tobytes("png")
    return base64.b64encode(png).decode()


def transcribe_image(image: str) -> str:
    messages = [{"role": "user", "content": [
        {"type": "text", "text": VISION_PROMPT},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}},
    ]}]
    provider, model = config.VISION_MODEL
    # copying text needs no reasoning; with thinking on, a page took 11k tokens and 90 s
    no_thinking = {"chat_template_kwargs": {"enable_thinking": False}}
    reply = llm.call_llm(provider, model, messages, agent="vision", extra_body=no_thinking)
    return (reply["content"] or "").strip()


def find_scanned_pages(session) -> list[tuple[Document, Page]]:
    found = []
    for document in session.exec(select(Document)).all():
        rows = session.exec(select(Page).where(Page.document_id == document.id, Page.from_image.is_(False))).all()
        with open_pdf(config.ROOT_DIR / document.path) as pdf:
            found += [(document, row) for row in rows if needs_vision(pdf[row.page_number - 1])]
    return found


def transcribe_all(max_pages: int, workers: int = 1) -> None:
    with db.get_session() as session:
        todo = find_scanned_pages(session)
        print(f"{len(todo)} scanned pages left, doing up to {max_pages}")
        todo = todo[:max_pages]
        for start in range(0, len(todo), workers):
            batch = todo[start:start + workers]
            # render here: pymupdf is not thread safe, only the API calls run in parallel
            images = [page_image(document.path, row.page_number) for document, row in batch]
            with ThreadPoolExecutor(workers) as pool:
                texts = list(pool.map(transcribe_image, images))
            for (document, row), text in zip(batch, texts):
                row.text = row.tables_md = text
                row.from_image = True
                session.add(row)
            session.commit()
            print(f"{start + len(batch)}/{len(todo)} done")


def load_pages(document: Document) -> list[Page]:
    pages = []
    with open_pdf(config.ROOT_DIR / document.path) as pdf:
        for number, page in enumerate(pdf, start=1):
            text = page.get_text().strip()
            pages.append(Page(
                document_id=document.id,
                page_number=number,
                text=text,
                tables_md=layout_rows(page),
                near_empty=len(text) < NEAR_EMPTY_CHARS,
            ))
    return pages


def tree_from_bookmarks(session, document: Document) -> list[TreeNode]:
    with open_pdf(config.ROOT_DIR / document.path) as pdf:
        last_page = len(pdf)
        # broken bookmarks point to page -1 or past the end
        toc = [(level, " ".join(title.split()), page) for level, title, page in pdf.get_toc() if 1 <= page <= last_page]

    nodes = []
    parents = []
    for i, (level, title, start) in enumerate(toc):
        # a section ends just before the next section at the same or a higher level
        next_start = next((p for lv, _, p in toc[i + 1:] if lv <= level and p > start), None)
        end = next_start - 1 if next_start else last_page
        while parents and parents[-1].level >= level:
            parents.pop()
        node = TreeNode(document_id=document.id, parent_id=parents[-1].id if parents else None,
                        title=title, level=level, page_start=start, page_end=end)
        session.add(node)
        session.flush()
        parents.append(node)
        nodes.append(node)
    return nodes


def build_trees() -> None:
    with db.get_session() as session:
        done = set(session.exec(select(TreeNode.document_id)).all())
        reports = session.exec(select(Document).where(Document.doc_type == "annual_report")).all()
        for document in reports:
            if document.id in done:
                continue
            nodes = tree_from_bookmarks(session, document)
            session.commit()
            print(f"{document.path}: {len(nodes)} sections")


def ingest_all() -> None:
    db.create_db()
    with open(config.DATA_DIR / "manifest.csv", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["path"].endswith(".pdf") and r["downloaded_on"]]

    with db.get_session() as session:
        done = set(session.exec(select(Document.path)).all())
        for row in rows:
            if row["path"] in done:
                continue
            document = Document(company=row["company"], sector=row["sector"], fy_end=row["fy_end"],
                                period=row["period"], doc_type=row["doc_type"], path=row["path"])
            session.add(document)
            session.flush()
            pages = load_pages(document)
            document.num_pages = len(pages)
            session.add_all(pages)
            # one commit per document, so a crash keeps everything before it
            session.commit()
            print(f"{row['path']}: {len(pages)} pages")


if __name__ == "__main__":
    ingest_all()
    build_trees()
    # vision calls only when asked: python -m equity_research.ingest 50
    transcribe_all(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
