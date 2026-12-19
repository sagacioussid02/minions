"""One-time backfill of project settings from manifests (design D6).

Writes, for each active project with no saved row, exactly what
``derive.derived_settings`` gives, as version 1 by ``"migration"``. A project
that already has a row is left alone, so running it twice changes nothing.
Dry run by default: it reports what it would write.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from minions.settings.derive import derived_settings, is_founder
from minions.settings.model import consent_state
from minions.settings.store import StaleSettingsError

if TYPE_CHECKING:
    from minions.models.manifest import Manifest
    from minions.settings.store import SettingsStoreLike

MIGRATION = "migration"

# The rows of the D6 table, as counted in the report.
CATEGORIES = (
    "founder: crew merges low and medium risk (high-risk PRs now come to the owner)",
    "tenant, consent active: crew merges low and medium risk",
    "tenant, no active consent: owner merges every PR",
    "already set up: left alone",
    "skipped: no tenant to record under",
    "failed to write",
)


@dataclass
class BackfillReport:
    dry_run: bool
    counts: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)

    @property
    def would_write(self) -> int:
        return sum(self.counts[c] for c in CATEGORIES[:3])

    def lines(self) -> list[str]:
        verb = "would write" if self.dry_run else "wrote"
        out = [
            f"Settings backfill ({'dry run' if self.dry_run else 'live'}): {verb} {self.would_write}"
        ]
        out += [f"  {self.counts[c]:>4}  {c}" for c in CATEGORIES if self.counts[c]]
        return out


def _category(m: Manifest, now: datetime) -> str:
    if is_founder(m):
        return CATEGORIES[0]
    s = derived_settings(m, now)
    return CATEGORIES[1] if consent_state(s.permissions.consent, now) == "active" else CATEGORIES[2]


def run_backfill(
    manifests: Iterable[Manifest],
    store: SettingsStoreLike,
    *,
    founder_tenant_id: str | None,
    dry_run: bool = True,
    now: datetime | None = None,
) -> BackfillReport:
    now = now or datetime.now(tz=UTC)
    report = BackfillReport(dry_run=dry_run)
    for m in manifests:
        tenant = m.tenant_id or (founder_tenant_id if is_founder(m) else None)
        if not tenant:
            report.counts[CATEGORIES[4]] += 1
            continue
        try:
            if store.get(tenant, m.name) is not None:
                report.counts[CATEGORIES[3]] += 1
                continue
            category = _category(m, now)
            if not dry_run:
                store.save(
                    tenant, m.name, derived_settings(m, now),
                    by=MIGRATION, expected_version=0, now=now,
                )  # fmt: skip
            report.counts[category] += 1
        except StaleSettingsError:
            report.counts[CATEGORIES[3]] += 1  # written by someone else meanwhile
        except Exception as e:  # noqa: BLE001 - report it and carry on
            report.counts[CATEGORIES[5]] += 1
            report.errors.append(f"{type(e).__name__}: {e}"[:200])
    return report
