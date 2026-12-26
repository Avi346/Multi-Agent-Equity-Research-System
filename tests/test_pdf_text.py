import pymupdf

from equity_research.pdf_text import layout_rows, open_pdf, pair_scanned_charts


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


def draw(page, places):
    # each text is centred on its x, the way a chart prints its numbers over the periods
    for text, x, y in places:
        page.insert_text((x - width(text) / 2, y), text, fontsize=10)


def test_each_chart_value_is_written_beside_the_period_under_it():
    page = pymupdf.open().new_page()
    draw(page, [("60.1%", 100, 160), ("59.6%", 160, 175), ("Q1FY26", 100, 250), ("Q1FY27", 160, 250),
                ("67,300", 300, 180), ("73,500", 360, 150), ("Q1FY26", 300, 250), ("Q1FY27", 360, 250),
                ("Occupancy", 130, 120), ("ARPOB", 330, 120)])
    # read as rows, the taller bar comes first and its quarter is lost
    assert layout_rows(page).splitlines()[1:3] == ["73,500", "60.1%"]
    assert layout_rows(page, is_slide=True) == (
        "Occupancy | ARPOB\nQ1FY26: 60.1% | Q1FY27: 59.6% | Q1FY26: 67,300 | Q1FY27: 73,500")


def test_a_period_with_a_footnote_mark_gets_its_value():
    page = pymupdf.open().new_page()
    draw(page, [("60,600", 100, 160), ("67,700", 160, 150), ("FY25", 100, 250), ("FY26*", 160, 250)])
    assert layout_rows(page, is_slide=True) == "FY25: 60,600 | FY26*: 67,700"


def test_charts_one_above_the_other_keep_their_own_values():
    page = pymupdf.open().new_page()
    draw(page, [("62%", 100, 120), ("60%", 160, 125), ("Q1FY26", 100, 160), ("Q1FY27", 160, 160),
                ("280", 100, 200), ("287", 160, 195), ("Q1FY26", 100, 240), ("Q1FY27", 160, 240)])
    assert layout_rows(page, is_slide=True) == "Q1FY26: 62% | Q1FY27: 60%\nQ1FY26: 280 | Q1FY27: 287"


def test_stacked_bars_give_a_period_several_values_from_the_top_down():
    page = pymupdf.open().new_page()
    draw(page, [("132", 100, 240), ("196", 160, 240), ("929", 100, 200), ("1,063", 160, 190), ("FY26", 100, 260),
                ("FY27", 160, 260), ("1,061", 100, 150), ("1,259", 160, 140)])
    assert layout_rows(page, is_slide=True) == "FY26: 1,061 / 929 / 132 | FY27: 1,259 / 1,063 / 196"


def test_periods_drawn_as_one_line_still_get_their_own_values():
    page = pymupdf.open().new_page()
    draw(page, [("7.0", 100, 160), ("8.8", 100 + width("Q1 FY26 "), 150)])
    page.insert_text((100 - width("Q1 FY26") / 2, 250), "Q1 FY26 Q1 FY27", fontsize=10)
    assert layout_rows(page, is_slide=True) == "Q1 FY26: 7.0 | Q1 FY27: 8.8"


def test_digits_printed_apart_are_not_taken_for_several_values():
    # 248 and 365, printed as "2 4 8" and "3 6 5"
    page = pymupdf.open().new_page()
    draw(page, [("2 4 8", 100, 160), ("3 6 5", 160, 150), ("Q1FY26", 100, 250), ("Q1FY27", 160, 250)])
    assert layout_rows(page, is_slide=True) == layout_rows(page)


def test_tables_on_a_slide_stay_as_they_are():
    page = pymupdf.open().new_page()
    for top in (100, 200):
        draw(page, [("Rs crore", 80, top), ("Q1FY27", 200, top), ("Q1FY26", 300, top),
                    ("Revenue", 80, top + 20), ("500", 200, top + 20), ("400", 300, top + 20),
                    ("Profit", 80, top + 40), ("50", 200, top + 40), ("40", 300, top + 40)])
    assert layout_rows(page, is_slide=True) == layout_rows(page)


def test_a_number_goes_only_to_a_period_with_nothing_in_between():
    page = pymupdf.open().new_page()
    # 45 stands over another chart's name; 4% stands beside the upper quarter, not over it; 67% is printed right
    # under the upper quarter. None of them belongs to the lower quarters
    draw(page, [("45", 100, 130), ("4%", 219, 130), ("Q1FY26", 100, 400), ("Q1FY27", 215, 400),
                ("Q4FY25", 300, 200), ("67%", 300, 214), ("Q4FY25", 300, 400), ("Q1FY27", 200, 200),
                ("New hospitals", 100, 300)])
    text = layout_rows(page, is_slide=True)
    assert "45 | 4%" in text and "67%" in text.splitlines()
    assert ": " not in text


def test_a_value_keeps_its_sign():
    page = pymupdf.open().new_page()
    draw(page, [("(8.3)", 100, 200), ("-6.1", 160, 210), ("Q1FY26", 100, 250), ("Q1FY27", 160, 250)])
    assert layout_rows(page, is_slide=True) == "Q1FY26: (8.3) | Q1FY27: -6.1"


def test_a_scanned_chart_is_matched_by_its_order():
    slide = "Sales Realisation\n3,761\n3,847\nQ2FY26\nQ1FY27\n1.3% decrease\n60.1%\n59.6%\nQ2 FY'26\nQ1 FY'27"
    text = " ".join(pair_scanned_charts(slide).split())
    assert text == "Sales Realisation Q2FY26: 3,761 Q1FY27: 3,847 1.3% decrease Q2 FY'26: 60.1% Q1 FY'27: 59.6%"


def test_a_scanned_chart_is_left_alone_when_the_match_is_unsure():
    # one number too many, a half-year bar beside the quarters, a quarter named twice, a single bar
    for slide in ["2\n7.0\n8.8\nQ4FY26\nQ1FY27", "7.0\n8.8\nQ4FY26\nQ1FY27\nH1FY27", "7.0\n8.8\nQ1FY27\nQ1FY27",
                  "7.0\nQ1FY27", ""]:
        assert pair_scanned_charts(slide) == slide
