import json

import pymupdf
from sqlmodel import Session, SQLModel, create_engine, select

from equity_research import config, db, llm
from equity_research.db import Document, Page
from equity_research.ingest import (
    blocks_toc,
    bookmarks_toc,
    covers_all_pages,
    find_contents_pages,
    layout_rows,
    load_pages,
    match_contents,
    needs_vision,
    open_pdf,
    read_contents,
    save_tree,
    section_ranges,
    transcribe_all,
)


def width(text, size=10):
    return pymupdf.get_text_length(text, fontsize=size)


def test_columns_are_split_by_big_gaps():
    page = pymupdf.open().new_page()
    page.insert_text((50, 100), "Revenue from operations", fontsize=10)
    page.insert_text((250, 100), "14,687.43", fontsize=10)
    page.insert_text((350, 100), "12,998.82", fontsize=10)
    assert layout_rows(page) == "Revenue from operations | 14,687.43 | 12,998.82"


def test_close_numbers_stay_in_separate_columns():
    page = pymupdf.open().new_page()
    page.insert_text((50, 100), "60.82", fontsize=10)
    page.insert_text((50 + width("60.82") + 2, 100), "13,250.95", fontsize=10)
    assert layout_rows(page) == "60.82 | 13,250.95"


def test_touching_digits_are_one_number():
    page = pymupdf.open().new_page()
    page.insert_text((50, 100), "1", fontsize=10)
    page.insert_text((50 + width("1"), 100), "4.45", fontsize=10)
    assert layout_rows(page) == "14.45"


def test_big_font_phrase_stays_in_one_cell():
    page = pymupdf.open().new_page()
    page.insert_text((50, 100), "Volume growth", fontsize=40)
    assert layout_rows(page) == "Volume growth"


def test_sideways_table_reads_like_a_normal_one():
    page = pymupdf.open().new_page()
    page.insert_text((100, 700), "Revenue", fontsize=10, rotate=90)
    page.insert_text((100, 500), "14,687.43", fontsize=10, rotate=90)
    page.insert_text((115, 700), "Other income", fontsize=10, rotate=90)
    page.insert_text((115, 500), "193.79", fontsize=10, rotate=90)
    assert layout_rows(page) == "Revenue | 14,687.43\nOther income | 193.79"


def test_portfolio_opens_the_attached_report(tmp_path):
    report = pymupdf.open()
    for _ in range(3):
        report.new_page()
    portfolio = pymupdf.open()
    portfolio.new_page()
    portfolio.embfile_add("report.pdf", report.tobytes(), filename="report.pdf")
    portfolio.save(tmp_path / "portfolio.pdf")

    assert len(open_pdf(tmp_path / "portfolio.pdf")) == 3


def test_scanned_and_empty_pages_need_vision():
    pdf = pymupdf.open()
    pdf.new_page().insert_text((50, 100), "Revenue from operations 14,687.43 " * 5, fontsize=6)
    pdf.new_page().insert_text((50, 100), "Revenue from operations 14,687.43 " * 5, fontsize=6, render_mode=3)
    pdf.new_page()

    assert [needs_vision(page) for page in pdf] == [False, True, True]


def test_transcribe_all_replaces_only_scanned_pages(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    pdf.new_page().insert_text((50, 100), "Revenue from operations 14,687.43 " * 5, fontsize=6)
    pdf.new_page().insert_text((50, 100), "Revenue from operati0ns 14,6B7.43 " * 5, fontsize=6, render_mode=3)
    pdf.save(tmp_path / "results.pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)

    calls = []
    def fake_call_llm(provider, model, messages, **kwargs):
        calls.append(kwargs)
        return {"content": "| Revenue from operations | 14,687.43 |"}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    with Session(engine) as session:
        document = Document(company="jupiter", sector="hospitals", fy_end="March",
                            period="FY27Q2", doc_type="results", path="results.pdf")
        session.add(document)
        session.flush()
        session.add_all(load_pages(document))
        session.commit()

    transcribe_all(max_pages=10)
    transcribe_all(max_pages=10)

    with Session(engine) as session:
        pages = session.exec(select(Page).order_by(Page.page_number)).all()
    assert len(calls) == 1
    assert calls[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert [p.from_image for p in pages] == [False, True]
    assert pages[1].text == "| Revenue from operations | 14,687.43 |"
    assert "Revenue from operations 14,687.43" in pages[0].text


def test_bookmarks_become_sections_with_page_ranges(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    for _ in range(10):
        pdf.new_page()
    pdf.set_toc([[1, "Chapter A", 1], [2, "Part A1", 1], [2, "Part A2", 4],
                 [1, "Chapter B", 7], [1, "Broken link", -1], [1, "Untitled", 2]])
    pdf.save(tmp_path / "annual_report.pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        document = Document(company="hero", sector="autos", fy_end="March",
                            period="FY26", doc_type="annual_report", path="annual_report.pdf")
        session.add(document)
        session.flush()
        nodes = {n.title: n for n in save_tree(session, document, section_ranges(bookmarks_toc(document), 10))}

        assert "Broken link" not in nodes
        assert (nodes["Chapter A"].page_start, nodes["Chapter A"].page_end) == (1, 6)
        assert (nodes["Part A1"].page_start, nodes["Part A1"].page_end) == (1, 3)
        assert (nodes["Part A2"].page_start, nodes["Part A2"].page_end) == (4, 6)
        # the bookmark that jumps back to page 2 must not cut Chapter B short
        assert (nodes["Chapter B"].page_start, nodes["Chapter B"].page_end) == (7, 10)
        assert nodes["Part A2"].parent_id == nodes["Chapter A"].id
        assert nodes["Chapter B"].parent_id is None


def test_contents_page_entries_are_checked_against_pages(monkeypatch):
    contents = "Contents\n" + "\n".join(f"{title} ..... {n}" for title, n in [
        ("Directors' Report", 1), ("Corporate Governance", 3), ("Balance Sheet", 5), ("Notice", 6),
        ("Auditors", 7), ("Cash Flow", 8), ("Equity", 9), ("Notes", 10)])
    texts = ["Annual Report 2025-26", contents, "DIRECTORS’ REPORT\nYour directors present", "1,234.56",
             "Report on CORPORATE GOVERNANCE", "Board meetings", "BALANCE SHEET as at March 31", "Other"]
    pages = [Page(document_id=1, page_number=n, text=t, tables_md=t) for n, t in enumerate(texts, start=1)]

    reply = {"entries": [{"title": "Directors' Report", "page": 1, "level": 1},
                         {"title": "Corporate Governance", "page": 3, "level": 1},
                         {"title": "Balance Sheet", "page": 5, "level": 1},
                         {"title": "Made Up Section", "page": 6, "level": 1}]}
    monkeypatch.setattr(llm, "call_llm", lambda *args, **kwargs: {"content": json.dumps(reply)})

    found = find_contents_pages(pages)
    entries = match_contents(read_contents(found), pages)

    assert [p.page_number for p in found] == [2]
    # printed page 1 is pdf page 3; the made-up entry is not on its page, so it is dropped
    assert entries == [(1, "Directors' Report", 3), (1, "Corporate Governance", 5), (1, "Balance Sheet", 7)]


def make_pages(texts):
    return [Page(document_id=1, page_number=n, text=t, tables_md=t) for n, t in enumerate(texts, start=1)]


def test_short_document_lists_pages_without_repeated_header():
    pages = make_pages(["ACME LIMITED\nStandalone results\nRevenue 100",
                        "ACME LIMITED\n| Particulars | Q2 |\n| --- | --- |\n| Revenue | 120 |",
                        "ACME LIMITED\nNotes to results"])
    assert blocks_toc(pages) == [(1, "Standalone results Revenue 100", 1),
                                 (1, "Particulars Q2 Revenue 120", 2),
                                 (1, "Notes to results", 3)]


def test_long_document_is_split_into_blocks():
    ranges = section_ranges(blocks_toc(make_pages([f"Page text {n}" for n in range(1, 46)])), 45)
    blocks = [(start, end) for level, _, start, end in ranges if level == 1]
    assert blocks == [(1, 10), (11, 20), (21, 30), (31, 40), (41, 45)]
    assert all(start == end for level, _, start, end in ranges if level == 2)


def test_front_pages_get_their_own_section():
    ranges = section_ranges([(1, "Notice", 5), (1, "Directors' Report", 10)], 20)
    assert ranges == [(1, "Pages 1-4", 1, 4), (1, "Notice", 5, 9), (1, "Directors' Report", 10, 20)]
    assert covers_all_pages(ranges, 20)


def test_tree_that_misses_pages_is_rejected():
    assert not covers_all_pages([(1, "A", 1, 3), (1, "B", 6, 10)], 10)


def test_load_pages_flags_near_empty_pages(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    pdf.new_page().insert_text((50, 100), "Revenue from operations " * 10, fontsize=6)
    pdf.new_page()
    pdf.save(tmp_path / "results.pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)

    pages = load_pages(Document(id=1, company="hero", sector="autos", fy_end="March",
                                period="FY27Q2", doc_type="results", path="results.pdf"))

    assert [p.page_number for p in pages] == [1, 2]
    assert [p.near_empty for p in pages] == [False, True]
    assert pages[0].document_id == 1
