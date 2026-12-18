"""The dossier the crew works from (openspec dossier-at-onboarding D6; task 5).

``accepted_dossier`` is the newest dossier the owner has settled, merged
into the repo or kept after declining its PR; until there is one, the newest
verified draft, which may still be waiting on the owner. The owner's own
onboarding Q&A and rejected drafts never count: the first is their words,
not the crew's analysis, and the second failed verification.

Planning (through the repo profile and its digest), the initiative signals
and ``minions dossier show`` read it. Freshness and refresh still look at
merged dossiers only, as before.
"""

from __future__ import annotations

from typing import Protocol

from minions.models.dossier import DossierDraft, DossierStatus

QA_CREW_VERSION = "onboarding-qa/v1"

SETTLED = (DossierStatus.MERGED, DossierStatus.KEPT)
VERIFIED = (DossierStatus.DRAFTED, DossierStatus.PR_OPEN)


class _Lists(Protocol):
    def list_for_project(
        self, project: str, status: DossierStatus | None = None, limit: int = 100
    ) -> list[DossierDraft]: ...


def pick_accepted(drafts: list[DossierDraft]) -> DossierDraft | None:
    crew = [d for d in drafts if d.crew_version != QA_CREW_VERSION]
    for statuses in (SETTLED, VERIFIED):
        found = [d for d in crew if d.status in statuses]
        if found:
            return max(found, key=lambda d: d.generated_at)
    return None


def accepted_dossier(store: _Lists, project: str) -> DossierDraft | None:
    return pick_accepted(store.list_for_project(project, limit=100))
