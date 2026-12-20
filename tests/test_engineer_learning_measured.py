"""engineer-learning task 3: before/after counts, and what the console reads."""

from __future__ import annotations

import json
from pathlib import Path

from minions.generated_stamp import unstamped
from minions.learning.reviews import document, measured
from tests.test_engineer_guidance import review

GENERATED = Path(__file__).resolve().parents[1] / "web/lib/generated/review-themes.json"

# The same PRs the console test (web/scripts/review-learning-test.cjs) uses.
SAMPLE = [
    (1, ["tests"]),
    (2, ["docs"]),
    (3, ["tests", "naming"]),  # tests on 2 of the last 5: the line appears after PR 3
    (4, []),
    (5, ["naming"]),  # naming on 2 of the last 5: its line appears after PR 5
    (6, ["tests"]),
    (7, []),
    (8, []),
]


def test_before_and_since_the_guidance_appeared() -> None:
    effects = measured([review(pr, themes) for pr, themes in SAMPLE])
    got = [(e.theme, e.before, e.before_prs, e.since, e.since_prs) for e in effects]
    assert got == [
        ("tests", 2, 3, 1, 5),
        ("naming", 2, 5, 0, 3),
    ]
    assert effects[0].line.startswith("Add tests")


def test_a_theme_that_never_repeats_is_not_measured() -> None:
    assert measured([review(1, ["docs"]), review(2, ["tests"])]) == []
    assert measured([]) == []


def test_the_console_reads_the_same_rules() -> None:
    # Regenerate with:
    #   PYTHONPATH=src python -c "import json; from minions.learning.reviews import document as d;
    #   print(json.dumps(d(), indent=2, ensure_ascii=False))" > web/lib/generated/review-themes.json
    data = json.loads(GENERATED.read_text())
    assert data["_generated"]["generator"] == "minions.learning.reviews.document"
    assert unstamped(data) == document()
