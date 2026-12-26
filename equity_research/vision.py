import base64
from concurrent.futures import ThreadPoolExecutor

import pymupdf
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.db import Document, Page
from equity_research.pdf_text import NEAR_EMPTY_CHARS, open_pdf, pair_scanned_charts


def invisible_share(page: pymupdf.Page) -> float:
    total = 0
    hidden = 0
    for span in page.get_texttrace():
        total += len(span["chars"])
        # type 3 is invisible text: the OCR layer a scanner puts over the image
        if span["type"] == 3:
            hidden += len(span["chars"])
    if total == 0:
        return 0.0
    return hidden / total


def needs_vision(page: pymupdf.Page) -> bool:
    if len(page.get_text().strip()) < NEAR_EMPTY_CHARS:
        return True
    return invisible_share(page) > 0.5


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
    no_thinking = {"chat_template_kwargs": {"enable_thinking": False}}
    reply = llm.call_llm(provider, model, messages, agent="vision", extra_body=no_thinking)
    content = reply["content"]
    if content is None:
        return ""
    return content.strip()


def find_scanned_pages(session) -> list[tuple[Document, Page]]:
    found = []
    for document in session.exec(select(Document)).all():
        query = select(Page).where(Page.document_id == document.id, Page.from_image.is_(False))
        rows = session.exec(query).all()
        with open_pdf(config.ROOT_DIR / document.path) as pdf:
            for row in rows:
                if needs_vision(pdf[row.page_number - 1]):
                    found.append((document, row))
    return found


def transcribe_all(max_pages: int, workers: int = 1) -> None:
    with db.get_session() as session:
        todo = find_scanned_pages(session)
        print(f"{len(todo)} scanned pages left, doing up to {max_pages}")
        todo = todo[:max_pages]
        for start in range(0, len(todo), workers):
            batch = todo[start:start + workers]
            # render here: pymupdf is not thread safe, only the API calls run in parallel
            images = []
            for document, row in batch:
                images.append(page_image(document.path, row.page_number))
            with ThreadPoolExecutor(workers) as pool:
                texts = list(pool.map(transcribe_image, images))
            for (document, row), text in zip(batch, texts):
                row.text = text
                row.tables_md = text
                if document.doc_type == "presentation":
                    row.tables_md = pair_scanned_charts(text)
                row.from_image = True
                session.add(row)
            session.commit()
            print(f"{start + len(batch)}/{len(todo)} done")
