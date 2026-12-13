import json

import pymupdf
from sqlmodel import Session, SQLModel, create_engine, select

from equity_research import config, db, llm
from equity_research.db import Document, Page, TreeNode
from equity_research.trees import (
    blocks_toc,
    bookmarks_toc,
    build_trees,
    choose_tree,
    covers_all_pages,
    find_contents_pages,
    match_contents,
    read_contents,
    save_tree,
    section_ranges,
    summarise_nodes,
    summarise_section,
)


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
        nodes = {}
        for node in save_tree(session, document, section_ranges(bookmarks_toc(document), 10)):
            nodes[node.title] = node

        assert "Broken link" not in nodes
        assert (nodes["Chapter A"].page_start, nodes["Chapter A"].page_end) == (1, 6)
        assert (nodes["Part A1"].page_start, nodes["Part A1"].page_end) == (1, 3)
        assert (nodes["Part A2"].page_start, nodes["Part A2"].page_end) == (4, 6)
        assert (nodes["Chapter B"].page_start, nodes["Chapter B"].page_end) == (7, 10)
        assert nodes["Part A2"].parent_id == nodes["Chapter A"].id
        assert nodes["Chapter B"].parent_id is None


def make_pages(texts):
    pages = []
    for number, text in enumerate(texts, start=1):
        pages.append(Page(document_id=1, page_number=number, text=text, tables_md=text))
    return pages


def contents_text(entries):
    lines = []
    for title, page in entries:
        lines.append(f"{title} ..... {page}")
    return "\n".join(lines)


def fake_llm_reply(monkeypatch, content):
    def fake_call_llm(*args, **kwargs):
        return {"content": content}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)


def test_contents_page_entries_are_checked_against_pages(monkeypatch):
    contents = "Contents\n" + contents_text([
        ("Directors' Report", 1), ("Corporate Governance", 3), ("Balance Sheet", 5), ("Notice", 6),
        ("Auditors", 7), ("Cash Flow", 8), ("Equity", 9), ("Notes", 10)])
    texts = ["Annual Report 2025-26", contents, "DIRECTORS’ REPORT\nYour directors present", "1,234.56",
             "Report on CORPORATE GOVERNANCE", "Board meetings", "BALANCE SHEET as at March 31", "Other"]
    pages = make_pages(texts)

    reply = {"entries": [{"title": "Directors' Report", "page": 1, "level": 1},
                         {"title": "Corporate Governance", "page": 3, "level": 1},
                         {"title": "Balance Sheet", "page": 5, "level": 1},
                         {"title": "Made Up Section", "page": 6, "level": 1}]}
    fake_llm_reply(monkeypatch, json.dumps(reply))

    found = find_contents_pages(pages)
    entries = match_contents(read_contents(found), pages)

    assert [p.page_number for p in found] == [2]
    assert entries == [(1, "Directors' Report", 3), (1, "Corporate Governance", 5), (1, "Balance Sheet", 7)]


def test_short_document_lists_pages_without_repeated_header():
    pages = make_pages(["ACME LIMITED\nStandalone results\nRevenue 100",
                        "ACME LIMITED\n| Particulars | Q2 |\n| --- | --- |\n| Revenue | 120 |",
                        "ACME LIMITED\nNotes to results"])
    assert blocks_toc(pages) == [(1, "Standalone results Revenue 100", 1),
                                 (1, "Particulars Q2 Revenue 120", 2),
                                 (1, "Notes to results", 3)]


def test_long_document_is_split_into_blocks():
    texts = []
    for number in range(1, 46):
        texts.append(f"Page text {number}")
    ranges = section_ranges(blocks_toc(make_pages(texts)), 45)

    blocks = []
    for level, _, start, end in ranges:
        if level == 1:
            blocks.append((start, end))
        else:
            assert start == end
    assert blocks == [(1, 10), (11, 20), (21, 30), (31, 40), (41, 45)]


def test_front_pages_get_their_own_section():
    ranges = section_ranges([(1, "Notice", 5), (1, "Directors' Report", 10)], 20)
    assert ranges == [(1, "Pages 1-4", 1, 4), (1, "Notice", 5, 9), (1, "Directors' Report", 10, 20)]
    assert covers_all_pages(ranges, 20)


def test_tree_that_misses_pages_is_rejected():
    assert not covers_all_pages([(1, "A", 1, 3), (1, "B", 6, 10)], 10)


def test_detailed_contents_page_beats_thin_bookmarks(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    for _ in range(10):
        pdf.new_page()
    pdf.set_toc([[1, "Part A", 2], [1, "Part B", 5], [1, "Part C", 8]])
    pdf.save(tmp_path / "annual_report.pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)

    titles = ["Notice", "Directors Report", "Governance", "Balance Sheet", "Cash Flow", "Notes"]
    contents = contents_text(zip(titles + ["Extra 1", "Extra 2"], range(2, 10)))
    pages = make_pages([contents] + titles + ["Other", "Other", "Other"])
    entries = []
    for title, page in zip(titles, range(2, 8)):
        entries.append({"title": title, "page": page, "level": 1})
    fake_llm_reply(monkeypatch, json.dumps({"entries": entries}))
    document = Document(company="hero", sector="autos", fy_end="March",
                        period="FY26", doc_type="annual_report", path="annual_report.pdf")

    method, ranges = choose_tree(document, pages)

    assert method == "contents page"
    section_titles = []
    for _, title, _, _ in ranges:
        section_titles.append(title)
    assert section_titles == ["Pages 1-1"] + titles


def test_broken_pdf_is_skipped_not_fatal(tmp_path, monkeypatch):
    (tmp_path / "broken.pdf").write_bytes(b"this is not a pdf")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    with Session(engine) as session:
        broken = Document(company="hero", sector="autos", fy_end="March",
                          period="FY26", doc_type="annual_report", path="broken.pdf", num_pages=1)
        fine = Document(company="hero", sector="autos", fy_end="March",
                        period="FY27Q2", doc_type="results", path="results.pdf", num_pages=1)
        session.add_all([broken, fine])
        session.flush()
        session.add_all([Page(document_id=broken.id, page_number=1, text="x", tables_md="x"),
                         Page(document_id=fine.id, page_number=1, text="Standalone results", tables_md="")])
        session.commit()

    failed = build_trees()

    with Session(engine) as session:
        titles = session.exec(select(TreeNode.title)).all()
    assert failed == ["broken.pdf"]
    assert titles == ["Standalone results"]


def test_only_multi_page_sections_of_long_documents_get_summaries(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    calls = []

    def fake_call_llm(provider, model, messages, **kwargs):
        calls.append(messages)
        return {"content": "Directors' report and corporate governance."}

    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    with Session(engine) as session:
        long_doc = Document(company="hero", sector="autos", fy_end="March", period="FY26",
                            doc_type="annual_report", path="ar.pdf", num_pages=40)
        short_doc = Document(company="hero", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="results", path="results.pdf", num_pages=5)
        session.add_all([long_doc, short_doc])
        session.flush()
        for n in range(1, 41):
            session.add(Page(document_id=long_doc.id, page_number=n, text=f"Board report page {n}"))
        session.add_all([
            TreeNode(document_id=long_doc.id, title="Pages 1-10", level=1, page_start=1, page_end=10),
            TreeNode(document_id=long_doc.id, title="Board report page 11", level=2, page_start=11, page_end=11),
            TreeNode(document_id=short_doc.id, title="Results", level=1, page_start=1, page_end=5),
        ])
        session.commit()

    summarise_nodes()
    summarise_nodes()

    with Session(engine) as session:
        summaries = []
        for node in session.exec(select(TreeNode).order_by(TreeNode.id)).all():
            summaries.append(node.summary)
    assert len(calls) == 1
    assert summaries == ["Directors' report and corporate governance.", "", ""]


def test_summary_with_figures_is_dropped(monkeypatch):
    fake_llm_reply(monkeypatch, "Revenue rose 12.5% to 14,687.43 crore.")
    assert summarise_section("some pages") == ""
