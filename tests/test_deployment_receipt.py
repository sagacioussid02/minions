"""Deployment receipt tests (crew-ships-end-to-end task 7, D8 / B4).

The receipt matches the *merge commit*, never the reviewed head and
never the latest head, and a URL probe alone never issues one.
"""

from __future__ import annotations

from pathlib import Path

from minions.deployments.receipt import DeploymentReceiptStore
from minions.deployments.store import DeploymentStore
from minions.models.deployment import (
    DeploymentRecord,
    DeploymentStatus,
    ResolvedDeployment,
)
from minions.scheduled.post_deploy_verify import (
    classify_run,
    verify_deployment_receipt,
)

PROJECT = "pilot"
PR = 42
REVIEWED = "a" * 40
MERGE = "b" * 40
MOVED_HEAD = "c" * 40


def _healthy_deployment(commit: str, build_id: str = "dpl_123") -> ResolvedDeployment:
    return ResolvedDeployment(
        build_id=build_id,
        commit_sha=commit,
        healthy=True,
        verification_result="healthy",
    )


def test_head_moved_after_merge_no_receipt(tmp_path: Path) -> None:
    # Only a healthy record/deployment for the *moved* head exists; the
    # merge commit itself has no deployment, so no receipt — the healthy
    # verdict for the new head must not attach to this merge.
    store = DeploymentStore(tmp_path / "deployments.json")
    store.save(
        DeploymentRecord(
            project=PROJECT,
            merge_sha=MOVED_HEAD,
            deploy_target="vercel",
            target_deploy_id="dpl_moved",
            status=DeploymentStatus.HEALTHY,
        )
    )
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment_store=store,
        deployment_lookup=lambda sha: None,
    )
    assert receipt is None
    # Same outcome when the resolver hands back the moved head's build.
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment=_healthy_deployment(MOVED_HEAD, build_id="dpl_moved"),
    )
    assert receipt is None


def test_exact_merge_commit_deployment_healthy_receipt_issued(tmp_path: Path) -> None:
    receipt_store = DeploymentReceiptStore(tmp_path / "receipts.json")
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment_lookup=lambda sha: _healthy_deployment(MERGE) if sha == MERGE else None,
        receipt_store=receipt_store,
    )
    assert receipt is not None
    assert receipt.pr_number == PR
    # Reviewed head and merge commit are separate fields, kept distinct.
    assert receipt.reviewed_head_sha == REVIEWED
    assert receipt.merge_commit_sha == MERGE
    assert receipt.reviewed_head_sha != receipt.merge_commit_sha
    assert receipt.deployed_build_id == "dpl_123"
    assert receipt.deployed_commit_sha == MERGE
    assert receipt.verification_result == "healthy"
    assert receipt.issued_at is not None
    assert receipt.verified_at is not None
    assert receipt.classification == "acceptance"
    assert receipt.is_acceptance_pass is True
    # Persisted and findable by the merge it proves.
    found = receipt_store.find_by_merge(PROJECT, PR, MERGE)
    assert found is not None
    assert found.id == receipt.id


def test_already_healthy_record_counts_only_for_merge_commit(tmp_path: Path) -> None:
    store = DeploymentStore(tmp_path / "deployments.json")
    store.save(
        DeploymentRecord(
            project=PROJECT,
            merge_sha=MERGE,
            deploy_target="vercel",
            target_deploy_id="dpl_merge",
            status=DeploymentStatus.HEALTHY,
        )
    )
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment_store=store,
    )
    assert receipt is not None
    assert receipt.deployed_build_id == "dpl_merge"
    assert receipt.deployed_commit_sha == MERGE


def test_reviewed_head_only_deployment_no_receipt() -> None:
    # Squash case: the deployed build is the reviewed head's, and the
    # merge commit is a different (new) SHA — no receipt.
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment=_healthy_deployment(REVIEWED),
    )
    assert receipt is None


def test_probe_only_health_no_receipt() -> None:
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        probe_healthy=True,
    )
    assert receipt is None


def test_unhealthy_merge_commit_deployment_no_receipt() -> None:
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment=ResolvedDeployment(
            build_id="dpl_bad",
            commit_sha=MERGE,
            healthy=False,
            verification_result="unhealthy",
        ),
    )
    assert receipt is None


def test_human_step_classifies_run_as_recovery_not_acceptance() -> None:
    receipt = verify_deployment_receipt(
        project=PROJECT,
        pr_number=PR,
        reviewed_head_sha=REVIEWED,
        merge_commit_sha=MERGE,
        deployment=_healthy_deployment(MERGE),
        human_merged=True,
    )
    assert receipt is not None
    assert receipt.human_steps == ["merge"]
    assert receipt.classification == "recovery_test"
    assert receipt.is_acceptance_pass is False
    assert classify_run(human_deployed=True) == "recovery_test"
    assert classify_run(human_steps=["verify"]) == "recovery_test"
    assert classify_run() == "acceptance"
