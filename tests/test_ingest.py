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
