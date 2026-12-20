from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.plugin_unit

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]

_NEKO_REPOSITORY_INPUT = {
    "required": False,
    "type": "string",
    "default": "Project-N-E-K-O/N.E.K.O",
}
_PLUGIN_ID_CHECK = '[[ ! "$PLUGIN_ID" =~ ^[a-z][a-z0-9_]*$ ]]'
_RUN_ATTEMPT_EVIDENCE = '"workflow_run_attempt": int(os.environ["GITHUB_RUN_ATTEMPT"])'


def _load_workflow(name: str) -> dict[str, Any]:
    path = REPOSITORY_ROOT / ".github" / "workflows" / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _workflow_call(workflow: dict[str, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the bare `on:` key as boolean True.
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict)
    return triggers["workflow_call"]


def _step(job: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [step for step in job["steps"] if step.get("name") == name]
    assert len(matches) == 1, f"expected exactly one step named {name!r}"
    return matches[0]


def test_reusable_verify_workflow_owns_the_market_checks_and_small_evidence() -> None:
    workflow = _load_workflow("plugin-market-verify.yml")

    assert _workflow_call(workflow)["inputs"]["neko-repository"] == _NEKO_REPOSITORY_INPUT
    jobs = workflow["jobs"]

    job = jobs["verify"]
    assert job["env"]["NEKO_REPOSITORY"] == "${{ inputs.neko-repository }}"
    validate = _step(job, "Validate workflow inputs")["run"]
    assert _PLUGIN_ID_CHECK in validate
    assert '[[ "${GITHUB_REF_TYPE}" != "tag" ]]' not in validate
    assert "refs/heads/main" in validate
    assert "neko-checkout-ref=" in validate
    assert _step(job, "Checkout N.E.K.O")["with"]["ref"] == "${{ steps.validate.outputs.neko-checkout-ref }}"
    assert _step(job, "Ruff check")["run"].startswith("uvx ruff==0.12.4 check")
    assert '--skip-tests' in _step(job, "Market verify check")["run"]
    assert 'check -r "${PLUGIN_ID}"' in _step(job, "Market verify check")["run"]

    verify_step_names = [s.get("name") for s in job["steps"]]
    assert "Sync plugin dependencies" in verify_step_names
    assert verify_step_names.index("Sync plugin dependencies") < verify_step_names.index("Market verify check")
    assert "Run plugin tests" not in verify_step_names

    plugin_tests = jobs["plugin-tests"]
    assert plugin_tests["needs"] == "verify"
    assert plugin_tests["permissions"] == {"contents": "read"}
    assert plugin_tests["outputs"]["neko-commit"] == "${{ steps.neko.outputs.commit }}"
    assert plugin_tests["env"]["MARKET_PACKAGE_NAME"] == "${{ needs.verify.outputs.package-name }}"
    assert plugin_tests["env"]["MARKET_PLUGIN_VERSION"] == "${{ needs.verify.outputs.plugin-version }}"
    plugin_test_step_names = [s.get("name") for s in plugin_tests["steps"]]
    assert "Sync plugin dependencies" not in plugin_test_step_names
    download_verify = _step(plugin_tests, "Download exact verify build output")
    assert download_verify["with"]["artifact-ids"] == "${{ needs.verify.outputs.artifact-id }}"
    assert (
        plugin_test_step_names.index("Download exact verify build output")
        < plugin_test_step_names.index("Restore verify vendor payload")
        < plugin_test_step_names.index("Restore locked test dependencies")
        < plugin_test_step_names.index("Run plugin tests")
    )

    evidence = jobs["evidence"]
    assert evidence["needs"] == ["verify", "plugin-tests"]
    assert evidence["env"]["PLUGIN_TESTS_NEKO_COMMIT"] == "${{ needs.plugin-tests.outputs.neko-commit }}"
    evidence_step_names = [s.get("name") for s in evidence["steps"]]
    assert "Upload verification artifact" in evidence_step_names
    assert evidence_step_names.index("Write Market evidence") < evidence_step_names.index("Upload verification artifact")
    evidence_script = _step(evidence, "Write Market evidence")["run"]
    assert "Actual package identity/version" in evidence_script
    assert "PLUGIN_TESTS_NEKO_COMMIT" in evidence_script
    assert _RUN_ATTEMPT_EVIDENCE in evidence_script
    assert "market-evidence.json" in evidence_script

    attest = jobs["attest"]
    assert attest["if"] == "github.event_name == 'push' || github.event_name == 'workflow_dispatch'"
    upload = _step(attest, "Upload Market evidence")
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["path"].endswith("/market-evidence.json")

    for check_job in (job, plugin_tests):
        verify_neko = _step(check_job, "Verify N.E.K.O checkout ref")["run"]
        assert "git -C neko rev-parse HEAD" in verify_neko
        assert "git -C neko rev-parse 'FETCH_HEAD^{commit}'" in verify_neko


def test_reusable_release_workflow_publishes_package_digest_evidence() -> None:
    workflow = _load_workflow("plugin-market-release.yml")

    assert _workflow_call(workflow)["inputs"]["neko-repository"] == _NEKO_REPOSITORY_INPUT
    jobs = workflow["jobs"]

    release = jobs["release"]
    assert release["env"]["NEKO_REPOSITORY"] == "${{ inputs.neko-repository }}"
    validate = _step(release, "Validate workflow inputs")["run"]
    assert _PLUGIN_ID_CHECK in validate
    assert '[[ "${GITHUB_REF_TYPE}" != "tag" ]]' in validate
    # The workflow checks the actual selected manifest/tag, replacing the CLI's
    # legacy root-directory/repository-name convention checks.
    assert "Release tag must match" in _step(release, "Mount plugin into N.E.K.O tree")["run"]
    assert 'check -r "${PLUGIN_ID}"' in _step(release, "Market release check")["run"]

    evidence_script = _step(jobs["evidence"], "Write Market evidence")["run"]
    assert "Actual package identity/version" in evidence_script
    assert "market-evidence.json" in evidence_script
    assert 'ref_type=os.environ["GITHUB_REF_TYPE"]' in evidence_script
    assert 'ref_name=os.environ["GITHUB_REF_NAME"]' in evidence_script
    assert _RUN_ATTEMPT_EVIDENCE in evidence_script

    attest = jobs["attest"]
    assert attest["if"] == "github.ref_type == 'tag'"
    assert _step(attest, "Upload Market evidence")["with"]["path"].endswith(
        "/market-evidence.json"
    )
    gh_release = _step(attest, "Create GitHub Release")
    assert gh_release["uses"].startswith("softprops/action-gh-release@")
    assert gh_release["with"]["fail_on_unmatched_files"] is True

    # R1111-02 & R1111-03: release keeps dependency sync for vendor/ packaging while
    # isolating plugin tests into plugin-tests, pinning main to the same commit, and
    # restricting neko-ref to main or semver release tags.
    release_step_names = [s.get("name") for s in release["steps"]]
    assert "--skip-tests" in _step(release, "Market release check")["run"]
    assert "Sync plugin dependencies" in release_step_names
    assert release_step_names.index("Sync plugin dependencies") < release_step_names.index("Market release check")
    assert "Run plugin tests" not in release_step_names
    plugin_tests = jobs["plugin-tests"]
    assert plugin_tests["needs"] == "release"
    assert plugin_tests["permissions"] == {"contents": "read"}
    assert plugin_tests["outputs"]["neko-commit"] == "${{ steps.neko.outputs.commit }}"
    assert plugin_tests["env"]["MARKET_PACKAGE_NAME"] == "${{ needs.release.outputs.package-name }}"
    plugin_test_step_names = [s.get("name") for s in plugin_tests["steps"]]
    assert "Sync plugin dependencies" not in plugin_test_step_names
    download_release = _step(plugin_tests, "Download exact release build output")
    assert download_release["with"]["artifact-ids"] == "${{ needs.release.outputs.artifact-id }}"
    assert (
        plugin_test_step_names.index("Download exact release build output")
        < plugin_test_step_names.index("Restore release vendor payload")
        < plugin_test_step_names.index("Restore locked test dependencies")
        < plugin_test_step_names.index("Run plugin tests")
    )
    assert jobs["evidence"]["needs"] == ["release", "plugin-tests"]
    assert jobs["evidence"]["env"]["PLUGIN_TESTS_NEKO_COMMIT"] == "${{ needs.plugin-tests.outputs.neko-commit }}"
    assert "PLUGIN_TESTS_NEKO_COMMIT" in evidence_script
    assert "refs/heads/main" in validate
    assert "neko-checkout-ref=" in validate
    assert _step(release, "Checkout N.E.K.O")["with"]["ref"] == "${{ steps.validate.outputs.neko-checkout-ref }}"
    for job in (release, plugin_tests):
        verify_neko = _step(job, "Verify N.E.K.O checkout ref")["run"]
        assert "git -C neko rev-parse HEAD" in verify_neko
        assert "git -C neko rev-parse 'FETCH_HEAD^{commit}'" in verify_neko


@pytest.mark.parametrize("mode", ["verify", "release"])
def test_plugin_tests_job_hands_nothing_to_the_signed_package(mode: str) -> None:
    """plugin-tests installs dependencies and runs plugin code; evidence must sign the build job's bytes."""
    jobs = _load_workflow(f"plugin-market-{mode}.yml")["jobs"]
    plugin_tests = jobs["plugin-tests"]
    assert plugin_tests["permissions"] == {"contents": "read"}
    assert set(plugin_tests["outputs"]) == {"neko-commit"}
    assert not any("upload-artifact" in step.get("uses", "") for step in plugin_tests["steps"])
    download = _step(jobs["evidence"], "Download exact build output")
    assert download["with"]["artifact-ids"] == f"${{{{ needs.{mode}.outputs.artifact-id }}}}"


def test_release_and_verify_restore_locked_test_dependencies_the_same_way() -> None:
    steps = {
        mode: _step(_load_workflow(f"plugin-market-{mode}.yml")["jobs"]["plugin-tests"], "Restore locked test dependencies")
        for mode in ("verify", "release")
    }
    assert steps["release"] == steps["verify"]
    assert steps["release"]["if"] == "steps.restore-vendor.outputs.needs-lock-sync == '1'"
