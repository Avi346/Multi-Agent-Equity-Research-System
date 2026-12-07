from sqlmodel import Session, SQLModel, create_engine, select

from equity_research.db import Document, Page, Run


def make_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_document_with_pages_round_trip(tmp_path):
    with make_session(tmp_path) as session:
        doc = Document(company="ultratech", sector="cement", fy_end="March", period="FY27Q2",
                       doc_type="results", path="data/raw/ultratech/FY27Q2/results.pdf", num_pages=2)
        session.add(doc)
        session.commit()
        session.add(Page(document_id=doc.id, page_number=1, text="Revenue from operations"))
        session.add(Page(document_id=doc.id, page_number=2, text="", near_empty=True))
        session.commit()

        saved = session.exec(select(Document).where(Document.company == "ultratech")).one()
        pages = session.exec(select(Page).where(Page.document_id == saved.id).order_by(Page.page_number)).all()

    assert saved.period == "FY27Q2"
    assert [p.page_number for p in pages] == [1, 2]
    assert pages[1].near_empty and not pages[0].from_image


def test_run_json_columns_round_trip(tmp_path):
    with make_session(tmp_path) as session:
        session.add(Run(question="q", companies=["fortis", "kims"], plan={"tasks": 2}))
        session.commit()
        run = session.exec(select(Run)).one()

    assert run.companies == ["fortis", "kims"]
    assert run.plan == {"tasks": 2}
