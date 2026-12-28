"""Lock CHECKER_VERSION to the canonical hash of checker sources (DECISIONS #40)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from sentinelai.checker.verdict import CHECKER_VERSION

REPO_ROOT = Path(__file__).resolve().parents[1]

# Any change to these files must bump CHECKER_VERSION in checker/verdict.py and
# add a new entry here (DECISIONS #40). 1.0 = checker that produced
# reports/r2_demo verdicts (ccfd6a0) plus the #38 scenario validators.
# 1.1 = 1.0 plus exposures (#44).
EXPECTED_HASHES: dict[str, str] = {
    "1.0": "03a5d25f434fa1543d44cb57b669df5c2000c8fb5e56abd6167d005803b99e39",
    "1.1": "675d50839b3eb9c2f094a0fa88eec63ab507317add7570178478fd36eeaa42b0",
}


def checker_source_hash() -> str:
    """Compute SHA-256 over checker/*.py and harness/scenario.py (CRLF->LF)."""
    checker_dir = REPO_ROOT / "src" / "sentinelai" / "checker"
    files = list(checker_dir.glob("*.py"))
    files.append(REPO_ROOT / "src" / "sentinelai" / "harness" / "scenario.py")
    entries = sorted((p.relative_to(REPO_ROOT).as_posix(), p) for p in files)

    hasher = hashlib.sha256()
    for rel_posix, path in entries:
        content = path.read_bytes().replace(b"\r\n", b"\n")
        hasher.update(rel_posix.encode("utf-8"))
        hasher.update(b"\n")
        hasher.update(str(len(content)).encode("ascii"))
        hasher.update(b"\n")
        hasher.update(content)
    return hasher.hexdigest()


def test_checker_version_locked_to_sources() -> None:
    assert CHECKER_VERSION in EXPECTED_HASHES, (
        f"CHECKER_VERSION '{CHECKER_VERSION}' is not recorded in EXPECTED_HASHES. "
        "Bump CHECKER_VERSION in checker/verdict.py and add its hash here (DECISIONS #40)."
    )
    actual = checker_source_hash()
    expected = EXPECTED_HASHES[CHECKER_VERSION]
    assert actual == expected, (
        f"Checker sources changed without bumping CHECKER_VERSION ('{CHECKER_VERSION}'). "
        f"Expected hash {expected}, got {actual}. "
        "Bump CHECKER_VERSION in checker/verdict.py and add a new entry to EXPECTED_HASHES (DECISIONS #40)."
    )
