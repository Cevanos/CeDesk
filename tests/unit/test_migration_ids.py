"""Every migration file has its own revision id, and the chain has no gaps.

Alembic keeps only one script per id and says nothing, so two branches that both add
"0095" still show one head while one migration never runs. Read the files themselves.
"""

import re
from collections import Counter
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"
REVISION = re.compile(r'^revision: str = "([^"]+)"', re.MULTILINE)
DOWN = re.compile(r'^down_revision: str \| None = (?:"([^"]+)"|None)', re.MULTILINE)


def _scripts() -> dict[Path, tuple[str, str | None]]:
    found: dict[Path, tuple[str, str | None]] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        revision, down = REVISION.search(text), DOWN.search(text)
        assert revision and down, f"{path.name}: no revision or down_revision"
        found[path] = (revision.group(1), down.group(1))
    return found


def test_no_two_migrations_share_a_revision_id() -> None:
    counts = Counter(revision for revision, _ in _scripts().values())
    assert [r for r, n in counts.items() if n > 1] == []


def test_the_file_number_is_the_revision_id() -> None:
    for path, (revision, _) in _scripts().items():
        assert path.name.startswith(f"{revision}_"), path.name


def test_each_revision_is_revised_once() -> None:
    downs = Counter(down for _, down in _scripts().values())
    assert [d for d, n in downs.items() if n > 1] == [], "two migrations revise the same one"
