"""Every close reason the code can write is allowed by the database."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

from minions.sprint_audit.store import ClosedBy

MIGRATIONS = Path(__file__).resolve().parents[1] / "src" / "minions" / "db" / "migrations"


def test_the_latest_closed_by_check_allows_every_close_reason() -> None:
    latest = None
    for path in sorted(MIGRATIONS.glob("*.sql")):
        text = path.read_text()
        for m in re.finditer(r"closed_by\s+IN\s*\(([^)]*)\)", text, re.IGNORECASE):
            latest = m.group(1)
    assert latest is not None
    allowed = set(re.findall(r"'([a-z_]+)'", latest))
    assert set(get_args(ClosedBy)) <= allowed
