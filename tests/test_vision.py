import pymupdf
from sqlmodel import Session, SQLModel, create_engine, select

from equity_research import config, db, llm
from equity_research.db import Document, Page
from equity_research.ingest import load_pages
from equity_research.vision import needs_vision, transcribe_all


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


def test_a_scanned_slide_gets_its_chart_values_beside_the_quarters(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    pdf.new_page()
    pdf.save(tmp_path / "slides.pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    transcription = "Sales Realisation\n5,034\n5,218\nQ4FY26\nQ1FY27\n19"
    monkeypatch.setattr(llm, "call_llm", lambda *args, **kwargs: {"content": transcription})

    with Session(engine) as session:
        document = Document(company="jupiter", sector="hospitals", fy_end="March", period="FY27Q1",
                            doc_type="presentation", path="slides.pdf")
        session.add(document)
        session.flush()
        session.add_all(load_pages(document))
        session.commit()
    transcribe_all(max_pages=1)

    with Session(engine) as session:
        page = session.exec(select(Page)).one()
    assert page.text == transcription
    assert page.tables_md.split("\n") == ["Sales Realisation", "", "", "Q4FY26: 5,034", "Q1FY27: 5,218", "19"]
