from collections import Counter

from sqlmodel import select

from equity_research import config, db
from equity_research.db import Document, Page, TreeNode
from equity_research.trees import covers_all_pages

REPORT = config.ROOT_DIR / "eval" / "results" / "coverage.md"
TYPES = ["annual_report", "results", "presentation", "transcript"]
METHODS = ["bookmarks", "contents page", "page previews", "failed"]


def main() -> None:
    methods = Counter()
    page_counts = Counter()
    uncovered = []
    short = []

    with db.get_session() as session:
        for document in session.exec(select(Document)).all():
            query = select(Page).where(Page.document_id == document.id).order_by(Page.page_number)
            pages = session.exec(query).all()
            nodes = session.exec(select(TreeNode).where(TreeNode.document_id == document.id)).all()

            methods[document.doc_type, document.tree_method or "failed"] += 1
            ranges = [(n.level, n.title, n.page_start, n.page_end) for n in nodes]
            if nodes and not covers_all_pages(ranges, len(pages)):
                uncovered.append(document.path)
            if len(pages) <= 2:
                short.append(f"{document.path} ({len(pages)} pages)")

            for page in pages:
                page_counts[document.doc_type, "pages"] += 1
                page_counts[document.doc_type, "vision"] += page.from_image
                page_counts[document.doc_type, "near empty"] += page.near_empty

    lines = ["# Coverage report", "", "## Trees", "",
             "| type | documents | " + " | ".join(METHODS) + " |",
             "|---" * (len(METHODS) + 2) + "|"]
    for doc_type in TYPES:
        counts = [methods[doc_type, method] for method in METHODS]
        lines.append(f"| {doc_type} | {sum(counts)} | " + " | ".join(str(c) for c in counts) + " |")
    lines += ["", f"Documents with pages outside their tree: {len(uncovered)}"]
    lines += [f"- {path}" for path in uncovered]

    lines += ["", "## Pages", "", "| type | pages | read by vision | near empty in pdf |",
              "|---|---|---|---|"]
    for doc_type in TYPES:
        row = [page_counts[doc_type, key] for key in ["pages", "vision", "near empty"]]
        lines.append(f"| {doc_type} | " + " | ".join(str(n) for n in row) + " |")

    lines += ["", "## Very short documents (2 pages or fewer)", ""]
    lines += [f"- {item}" for item in short] or ["None"]

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
