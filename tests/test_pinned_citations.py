"""beta-startup-lifecycle task 5: pinned citations.

With ``pinned=True`` the dossier verifier checks every citation against the
Git object at ``commit_sha`` only. The legacy default is unchanged.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from minions.crews.discoverer import verify_dossier
from tests.test_discoverer import _full_dossier, _init_repo


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_a_clean_checkout_passes_pinned(tmp_path: Path) -> None:
    root, sha = _init_repo(tmp_path)
    result = verify_dossier(_full_dossier(sha), root=root, commit_sha=sha, pinned=True)
    assert result.ok, result.log


def test_a_file_only_on_disk_fails_pinned_but_not_legacy(tmp_path: Path) -> None:
    root, sha = _init_repo(tmp_path)
    (root / "src" / "new.py").write_text("x = 1\n")  # untracked
    md = _full_dossier(sha, ["See `src/new.py:1`."])
    assert verify_dossier(md, root=root, commit_sha=sha).ok
    pinned = verify_dossier(md, root=root, commit_sha=sha, pinned=True)
    assert not pinned.ok
    assert "src/new.py:1` -> path does not exist at commit_sha" in pinned.log


def test_a_dirty_checkout_fails_pinned(tmp_path: Path) -> None:
    root, sha = _init_repo(tmp_path)
    (root / "src" / "x.py").write_text("# line 1\n" * 80)
    result = verify_dossier(_full_dossier(sha), root=root, commit_sha=sha, pinned=True)
    assert not result.ok
    assert "uncommitted changes" in result.log


def test_lines_past_the_committed_file_fail_even_if_the_disk_is_longer(tmp_path: Path) -> None:
    root, sha = _init_repo(tmp_path)
    (root / "src" / "x.py").write_text("# line 1\n" * 80)
    _git(root, "commit", "-qam", "longer")
    md = _full_dossier(sha, ["See `src/x.py:60-70`."])
    result = verify_dossier(md, root=root, commit_sha=sha, pinned=True)
    assert not result.ok
    assert "end line 70 > file length 50" in result.log


def test_the_last_line_counts_exactly(tmp_path: Path) -> None:
    root, sha = _init_repo(tmp_path)
    ok = verify_dossier(
        _full_dossier(sha, ["`src/x.py:50`"]), root=root, commit_sha=sha, pinned=True
    )
    past = verify_dossier(
        _full_dossier(sha, ["`src/x.py:51`"]), root=root, commit_sha=sha, pinned=True
    )
    assert ok.ok
    assert not past.ok


def test_a_missing_or_unknown_commit_fails_pinned(tmp_path: Path) -> None:
    root, _sha = _init_repo(tmp_path)
    for bad in ("unknown", "0" * 40, "abc123"):
        result = verify_dossier(_full_dossier(bad), root=root, commit_sha=bad, pinned=True)
        assert not result.ok, bad


def test_a_tree_id_is_not_a_commit(tmp_path: Path) -> None:
    root, sha = _init_repo(tmp_path)
    tree = _git(root, "rev-parse", f"{sha}^{{tree}}")
    result = verify_dossier(_full_dossier(tree), root=root, commit_sha=tree, pinned=True)
    assert not result.ok
    assert "not a commit" in result.log
