import csv
import sys

from sqlmodel import select

from equity_research import config, db
from equity_research.db import Document, Page
from equity_research.pdf_text import NEAR_EMPTY_CHARS, layout_rows, open_pdf
from equity_research.trees import build_trees, summarise_nodes
from equity_research.vision import transcribe_all


def load_pages(document: Document) -> list[Page]:
    pages = []
    with open_pdf(config.ROOT_DIR / document.path) as pdf:
        for number, page in enumerate(pdf, start=1):
            text = page.get_text().strip()
            pages.append(Page(
                document_id=document.id,
                page_number=number,
                text=text,
                tables_md=layout_rows(page, is_slide=document.doc_type == "presentation"),
                near_empty=len(text) < NEAR_EMPTY_CHARS,
            ))
    return pages


def ingest_all() -> None:
    db.create_db()
    with open(config.DATA_DIR / "manifest.csv", encoding="utf-8") as f:
        rows = []
        for row in csv.DictReader(f):
            if row["path"].endswith(".pdf") and row["downloaded_on"]:
                rows.append(row)

    with db.get_session() as session:
        done = set(session.exec(select(Document.path)).all())
        for row in rows:
            if row["path"] in done:
                continue
            document = Document(company=row["company"], sector=row["sector"], fy_end=row["fy_end"],
                                period=row["period"], doc_type=row["doc_type"], path=row["path"])
            session.add(document)
            session.flush()
            try:
                pages = load_pages(document)
            except (RuntimeError, ValueError, OSError) as error:
                session.rollback()
                print(f"{row['path']}: failed ({type(error).__name__}: {error})")
                continue
            document.num_pages = len(pages)
            session.add_all(pages)
            session.commit()
            print(f"{row['path']}: {len(pages)} pages")


if __name__ == "__main__":
    ingest_all()
    build_trees()
    summarise_nodes()
    max_pages = 0
    if len(sys.argv) > 1:
        max_pages = int(sys.argv[1])
    transcribe_all(max_pages)
