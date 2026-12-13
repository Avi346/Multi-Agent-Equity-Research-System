import pymupdf

from scripts.check_manifest import check_splits, text_share


def make_pdf(path, pages):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_textbox(page.rect, text)
    doc.save(path)


def test_text_share_counts_only_real_text_pages(tmp_path):
    path = tmp_path / "a.pdf"
    make_pdf(path, ["word " * 100, "page 2", ""])
    assert text_share(path) == 1 / 3


def test_check_splits_flags_wrong_counts():
    rows = [{"sector": "cement", "company": "a", "split": "dev"}]
    for number in range(5):
        rows.append({"sector": "cement", "company": f"t{number}", "split": "test"})
    rows += [{"sector": "autos", "company": "b", "split": "test"}]
    assert check_splits(rows) == ["autos: 0 dev, 1 test"]
