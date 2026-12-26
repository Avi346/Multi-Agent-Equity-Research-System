import pymupdf

from equity_research import config
from equity_research.db import Document
from equity_research.ingest import load_pages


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


def test_only_slides_get_their_chart_values_beside_the_periods(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    page = pdf.new_page()
    for text, x, y in [("59.6%", 160, 175), ("60.1%", 100, 160), ("Q1FY26", 100, 250), ("Q1FY27", 160, 250)]:
        page.insert_text((x, y), text, fontsize=10)
    pdf.save(tmp_path / "filing.pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)

    rows = {}
    for doc_type in ["presentation", "results"]:
        document = Document(id=1, company="jupiter", sector="hospitals", fy_end="March", period="FY27Q1",
                            doc_type=doc_type, path="filing.pdf")
        rows[doc_type] = load_pages(document)[0].tables_md
    assert rows["presentation"] == "Q1FY26: 60.1% | Q1FY27: 59.6%"
    assert rows["results"] == "60.1%\n59.6%\nQ1FY26 | Q1FY27"
