import pymupdf

from equity_research import config
from equity_research.db import Document
from equity_research.ingest import layout_rows, load_pages, open_pdf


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
