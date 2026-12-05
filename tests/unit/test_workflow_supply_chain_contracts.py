"""Supply-chain and workflow security contract tests for .github/ workflows, dependabot, and CODEOWNERS."""

from __future__ import annotations

import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
CODEOWNERS = ROOT / ".github" / "CODEOWNERS"

_SHA_PINNED_USES_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")
_EXPR_RE = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)


def _iter_workflows() -> list[tuple[Path, dict]]:
    paths = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert len(paths) >= 24
    loaded: list[tuple[Path, dict]] = []
    for path in paths:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"{path.name} did not parse as a mapping"
        loaded.append((path, data))
    return loaded


def test_all_workflows_declare_top_level_permissions_and_sha_pinned_actions() -> None:
    """C11-007: All workflows must declare explicit top-level permissions and 40-char SHA-pinned third-party uses."""
    for path, wf in _iter_workflows():
        assert "permissions" in wf, f"{path.name} is missing top-level permissions:"
        assert isinstance(wf["permissions"], dict), f"{path.name} permissions must be a mapping"

        jobs = wf.get("jobs") or {}
        assert isinstance(jobs, dict) and jobs, f"{path.name} has no jobs"
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            job_uses = job.get("uses")
            if isinstance(job_uses, str) and not job_uses.startswith("./"):
                assert _SHA_PINNED_USES_RE.fullmatch(job_uses), (
                    f"{path.name} job {job_id} uses unpinned workflow {job_uses!r}"
                )
            for idx, step in enumerate(job.get("steps") or ()):
                if not isinstance(step, dict):
                    continue
                uses = step.get("uses")
                if not isinstance(uses, str) or uses.startswith("./"):
                    continue
                assert _SHA_PINNED_USES_RE.fullmatch(uses), (
                    f"{path.name} job {job_id} step {idx} ({step.get('name', '<unnamed>')}) "
                    f"uses unpinned action {uses!r}"
                )


def test_dependabot_covers_github_actions_and_all_dockerfiles() -> None:
    """C11-007: Dependabot must monitor github-actions and all Docker directories."""
    data = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    updates = data["updates"]
    pairs = {(entry["package-ecosystem"], entry["directory"]) for entry in updates}
    assert ("github-actions", "/") in pairs
    assert ("docker", "/docker") in pairs
    assert ("docker", "/local_server/survey_server") in pairs
    assert ("docker", "/local_server/telemetry_server") in pairs


def test_codeowners_protects_ci_scripts_and_docker_and_pr_report_gate_uses_base_script() -> None:
    """C11-003: CODEOWNERS must protect .github/, scripts/, docker/; pr-report-gate must execute base check_pr_report.py."""
    entries: dict[str, list[str]] = {}
    for line in CODEOWNERS.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        entries[parts[0]] = parts[1:]

    for protected in ("/app/", "/main_logic/", "/memory/", "/.github/", "/scripts/", "/docker/"):
        assert protected in entries, f"CODEOWNERS missing {protected}"
        assert "@wehos" in entries[protected]

    gate_wf = yaml.safe_load((WORKFLOWS_DIR / "pr-report-gate.yml").read_text(encoding="utf-8"))
    gate_step = next(
        s for s in gate_wf["jobs"]["pr-report-gate"]["steps"]
        if s.get("name") == "Require change reports in the PR body"
    )
    run_script = gate_step["run"]
    assert 'git show "origin/${BASE_REF}:scripts/check_pr_report.py"' in run_script
    assert "scripts/.base_check_pr_report." in run_script
    assert "trap 'rm -f" in run_script
    assert 'gate_script="$tmp_gate_script"' in run_script
    assert 'python -I "$gate_script" --base "origin/${BASE_REF}"' in run_script
    assert "python scripts/check_pr_report.py" not in run_script
    assert "python -I scripts/check_pr_report.py" not in run_script


def test_docker_multi_arch_has_no_inline_expressions_in_run_and_validates_version() -> None:
    """C11-005: docker-multi-arch.yml must bind all expressions via env: and validate INPUT_VERSION."""
    wf = yaml.safe_load((WORKFLOWS_DIR / "docker-multi-arch.yml").read_text(encoding="utf-8"))
    for job_id, job in wf["jobs"].items():
        for idx, step in enumerate(job.get("steps") or ()):
            run_block = step.get("run")
            if not isinstance(run_block, str):
                continue
            matches = _EXPR_RE.findall(run_block)
            assert not matches, (
                f"docker-multi-arch.yml job {job_id} step {idx} ({step.get('name')}) "
                f"interpolates expressions inside run: {matches}"
            )

    version_calc = next(
        s for s in wf["jobs"]["calculate-version"]["steps"]
        if s.get("id") == "version_calc"
    )
    assert "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$" in version_calc["run"]
    assert "INPUT_VERSION" in version_calc["env"]
