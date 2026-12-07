import csv
import sys
from collections import Counter
from pathlib import Path

import pymupdf

ROOT = Path(__file__).parent.parent
MANIFEST = ROOT / "data" / "manifest.csv"
MIN_TEXT_CHARS = 200
LOW_TEXT_SHARE = 0.7


def text_share(path: Path) -> float:
    with pymupdf.open(path) as doc:
        if len(doc) == 0:
            return 0.0
        text_pages = sum(1 for page in doc if len(page.get_text().strip()) >= MIN_TEXT_CHARS)
        return text_pages / len(doc)


def has_xbrl_facts(path: Path) -> bool:
    return "ix:nonFraction" in path.read_text(encoding="utf-8", errors="ignore")


def check_row(row: dict) -> tuple[str, float | None]:
    path = ROOT / row["path"]
    if not row["source_url"] and not path.exists():
        return "not published", None
    if not path.exists():
        return "missing file", None
    if path.suffix == ".pdf":
        try:
            share = text_share(path)
        except (RuntimeError, ValueError):
            return "pdf does not open", None
        return ("ok" if share > 0 else "no text layer"), share
    return ("ok" if has_xbrl_facts(path) else "no xbrl facts"), None


def check_splits(rows: list[dict]) -> list[str]:
    companies = {(r["sector"], r["company"], r["split"]) for r in rows}
    counts = Counter((sector, split) for sector, _, split in companies)
    problems = []
    for sector in sorted({sector for sector, _, _ in companies}):
        if counts[(sector, "dev")] != 1 or counts[(sector, "test")] != 5:
            problems.append(f"{sector}: {counts[(sector, 'dev')]} dev, {counts[(sector, 'test')]} test")
    return problems


def main() -> None:
    with open(MANIFEST, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    problems = check_splits(rows)
    for path, count in Counter(r["path"] for r in rows).items():
        if count > 1:
            problems.append(f"duplicate path: {path}")

    statuses = Counter()
    low_text = []
    for row in rows:
        status, share = check_row(row)
        statuses[status] += 1
        if status not in ("ok", "not published"):
            problems.append(f"{status}: {row['path']}")
        if share is not None and share < LOW_TEXT_SHARE:
            low_text.append((share, row["path"]))

    print(f"{len(rows)} rows: " + ", ".join(f"{n} {s}" for s, n in statuses.most_common()))
    print(f"\n{len(low_text)} PDFs with less than {LOW_TEXT_SHARE:.0%} text pages:")
    for share, path in sorted(low_text):
        print(f"  {share:.0%}  {path}")
    print(f"\n{len(problems)} problems")
    for problem in problems:
        print(f"  {problem}")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
