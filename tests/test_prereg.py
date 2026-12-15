import hashlib
import re
from pathlib import Path

EVAL_DIR = Path(__file__).parent.parent / "eval"
GOLD_DIR = EVAL_DIR / "gold"


def file_hash(path: Path) -> str:
    # line endings are made the same first: git may check files out with Windows line endings
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def frozen_hashes() -> dict:
    text = (EVAL_DIR / "PREREGISTRATION.md").read_text(encoding="utf-8")
    hashes = {}
    for name, digest in re.findall(r"^\| `([\w.]+)` \| `([0-9a-f]{64})` \|", text, flags=re.MULTILINE):
        hashes[name] = digest
    return hashes


def test_gold_files_match_the_preregistered_hashes():
    hashes = frozen_hashes()
    names = []
    for path in sorted(GOLD_DIR.iterdir()):
        names.append(path.name)
        assert path.name in hashes, f"{path.name} is not in PREREGISTRATION.md"
        assert file_hash(path) == hashes[path.name], f"{path.name} changed after pre-registration"
    for name in hashes:
        assert name in names, f"{name} is pre-registered but missing"
