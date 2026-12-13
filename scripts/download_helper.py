import csv
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
MANIFEST = ROOT / "data" / "manifest.csv"
PAUSE_SECONDS = 5


def read_manifest() -> list[dict]:
    with open(MANIFEST, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_manifest(rows: list[dict]) -> None:
    with open(MANIFEST, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def looks_right(content: bytes, path: str) -> bool:
    if path.endswith(".pdf"):
        return content.startswith(b"%PDF")
    return content.lstrip().startswith(b"<")


def main() -> None:
    rows = read_manifest()
    todo = []
    for row in rows:
        if row["source_url"] and not (ROOT / row["path"]).exists():
            todo.append(row)
    print(f"{len(todo)} files to download")

    for i, row in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {row['path']}", flush=True)
        try:
            content = download(row["source_url"])
        except OSError:
            time.sleep(30)
            try:
                content = download(row["source_url"])
            except OSError as e:
                sys.exit(f"stopped: {e}")
        if not looks_right(content, row["path"]):
            print("  skipped: not a valid file")
            time.sleep(PAUSE_SECONDS)
            continue

        path = ROOT / row["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        row["downloaded_on"] = date.today().isoformat()
        save_manifest(rows)
        time.sleep(PAUSE_SECONDS)

    print("done")


if __name__ == "__main__":
    main()
