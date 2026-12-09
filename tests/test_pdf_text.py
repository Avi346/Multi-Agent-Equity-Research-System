import pymupdf

from equity_research.pdf_text import layout_rows, open_pdf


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
