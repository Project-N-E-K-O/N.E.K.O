"""Contracts that keep the nightly desktop release publishable.

Two failure modes left the repository without any nightly release
(2026-10-27..29): the old release was deleted before the new one finished
uploading, and macOS assets crossed GitHub's 2 GiB per-asset limit because
upload-artifact expanded the Chrome framework symlinks into three copies.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "build-desktop.yml"


def _load() -> dict:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict)
    return workflow


def _steps(workflow: dict, job: str) -> list[dict]:
    return workflow["jobs"][job]["steps"]


def _names(workflow: dict, job: str) -> list[str]:
    return [step.get("name") for step in _steps(workflow, job)]


def _step(workflow: dict, job: str, name: str) -> dict:
    return next(step for step in _steps(workflow, job) if step.get("name") == name)


def test_unix_backend_is_uploaded_as_tarball_to_keep_symlinks() -> None:
    workflow = _load()
    names = _names(workflow, "build-python")
    assert names.index("Pack Python backend (Unix)") < names.index(
        "Upload Python backend artifact"
    )
    # Packing must come after the last re-sign, or the tarball holds a stale seal.
    assert names.index("Re-sign macOS backend after post-processing") < names.index(
        "Pack Python backend (Unix)"
    )

    pack = _step(workflow, "build-python", "Pack Python backend (Unix)")
    assert pack["if"] == "runner.os != 'Windows'"
    assert "COPYFILE_DISABLE=1 tar -C dist/Xiao8 -czf dist/python-backend.tar.gz ." in (
        pack["run"]
    )

    upload = _step(workflow, "build-python", "Upload Python backend artifact")
    assert upload["with"]["path"] == (
        "${{ runner.os == 'Windows' && 'dist/Xiao8/' || 'dist/python-backend.tar.gz' }}"
    )


def test_electron_build_unpacks_backend_before_using_it() -> None:
    workflow = _load()
    names = _names(workflow, "build-electron")
    download = names.index("Download Python backend artifact")
    unpack = names.index("Unpack Python backend (Unix)")
    assert download < unpack < names.index("Make server binary executable (Unix)")

    step = _step(workflow, "build-electron", "Unpack Python backend (Unix)")
    assert step["if"] == "runner.os != 'Windows'"
    assert "tar -xzf electron-app/bin/python-backend.tar.gz -C electron-app/bin" in (
        step["run"]
    )
    assert "rm -f electron-app/bin/python-backend.tar.gz" in step["run"]


def test_nightly_backend_zip_keeps_symlinks_from_tarball() -> None:
    organize = _step(_load(), "nightly", "Organize release files")["run"]
    assert 'if [ -f "$dir/python-backend.tar.gz" ]; then' in organize
    assert 'tar -xzf "$dir/python-backend.tar.gz" -C "$staging"' in organize
    assert "zip -qry" in organize


def test_asset_sizes_are_checked_before_any_release_is_touched() -> None:
    workflow = _load()
    names = _names(workflow, "nightly")
    check = names.index("Check release asset sizes")
    assert check < names.index("Create nightly release")
    assert check < names.index("Create or update Windows nightly release")

    step = _step(workflow, "nightly", "Check release asset sizes")
    # Shared by the full and Windows-only nightly.
    assert "if" not in step
    assert "limit=$((2 * 1024 * 1024 * 1024))" in step["run"]
    assert "(( size >= limit ))" in step["run"]


def _matrix_branches(workflow: dict, job: str) -> tuple[list[dict], list[dict]]:
    include = workflow["jobs"][job]["strategy"]["matrix"]["include"]
    branches = re.findall(r"'(\[\{.*?\}\])'", include)
    assert len(branches) == 2, f"unexpected matrix expression for {job}: {include[:120]}"
    return json.loads(branches[0]), json.loads(branches[1])


def test_nightly_job_requires_successful_backend_and_electron_builds() -> None:
    """Prevent a runner-cancelled build-electron leg from publishing a partial nightly."""
    workflow = _load()
    condition = workflow["jobs"]["nightly"]["if"]
    assert "always()" not in condition
    assert "!= 'failure'" not in condition
    assert "success()" in condition
    assert "needs.build-python.result == 'success'" in condition
    assert "needs.build-electron.result == 'success'" in condition


def test_nightly_schedule_uses_off_peak_overnight_beijing_window() -> None:
    """Keep the daily cron off top-of-hour UTC 00:00 spikes and in ~04:xx Beijing time."""
    workflow = _load()
    triggers = workflow.get("on", workflow.get(True))
    schedules = triggers["schedule"]
    assert len(schedules) == 1
    cron = schedules[0]["cron"]
    minute_str, hour_str, *_ = cron.split()
    minute = int(minute_str)
    hour = int(hour_str)
    assert cron != "0 0 * * *"
    assert minute not in (0, 30)
    assert hour == 20


def test_required_platform_artifacts_step_runs_before_repack_and_release() -> None:
    workflow = _load()
    names = _names(workflow, "nightly")
    download = names.index("Download all artifacts")
    verify = names.index("Verify required platform artifacts")
    organize = names.index("Organize release files")
    assert download < verify < organize
    assert verify < names.index("Create nightly release")
    assert verify < names.index("Create or update Windows nightly release")

    step = _step(workflow, "nightly", "Verify required platform artifacts")
    assert "if" not in step
    assert step["env"]["WINDOWS_ONLY"] == "${{ inputs.windows_only == true }}"
    assert "${{" not in step["run"]


# --- Behavioural tests: run the real "Create nightly release" script against a fake gh ---

# Stands in for the GitHub CLI. Keeps releases and tags in a JSON file and only
# understands the calls the publish script makes.
_FAKE_GH = r'''
import json, os, re, sys

state_path = os.environ["FAKE_GH_STATE"]
with open(state_path, encoding="utf-8") as fh:
    state = json.load(fh)
args = sys.argv[1:]
state["log"].append(" ".join(args))


def save(code=0):
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    sys.exit(code)


def release(rid):
    return next(r for r in state["releases"] if r["id"] == rid)


def jq_condition(expr):
    # Supports the select(...) shapes the script builds on top of the staging prefix.
    cond = re.search(r'startswith\("nightly-staging-"\)\) and \((.*)\)\) \| \.id$', expr).group(1)
    cond = cond.replace(".draft | not", "not r['draft']").replace(".draft", "r['draft']")
    cond = re.sub(r'\.tag_name == "([^"]*)"', r"r['tag_name'] == '\1'", cond)
    cond = re.sub(r"\.id != (\d+)", r"r['id'] != \1", cond)
    return lambda r: r["tag_name"].startswith("nightly-staging-") and eval(cond)


def listed(r):
    # "stale": the list endpoint still shows the tag a release had before its last PATCH.
    return {**r, "tag_name": r.get("listed_tag", r["tag_name"])} if "stale" in fail else r


def fields(rest):
    out = {}
    for flag, kv in zip(rest[::2], rest[1::2]):
        key, _, value = kv.partition("=")
        out[key] = {"true": True, "false": False}.get(value, value) if flag == "-F" else value
    return out


def option_value(argv, flag):
    if flag in argv:
        return argv[argv.index(flag) + 1]
    return None


def deny_403():
    print(
        "HTTP 403: Resource not accessible by integration "
        "(https://api.github.com/repos/owner/repo/releases)",
        file=sys.stderr,
    )
    save(1)


fail = set(os.environ.get("FAKE_GH_FAIL", "").split(","))
default_branch = state.get("default_branch", "main")
if args[:2] == ["api", "--paginate"]:
    if "list" in fail:
        save(1)
    keep = jq_condition(args[args.index("--jq") + 1])
    print("\n".join(str(r["id"]) for r in state["releases"] if keep(listed(r))))
    save()
if args[0] == "api" and args[1] != "-X":
    endpoint = args[1]
    if endpoint == "repos/owner/repo":
        print(default_branch)
        save()
    if "/git/trees/" in endpoint and endpoint.endswith(":.github/workflows"):
        if "tree_error" in fail:
            save(1)
        ref = endpoint.split("/git/trees/", 1)[1].split(":", 1)[0]
        print(state.get("workflow_trees", {}).get(ref, "tree-same"))
        save()
    if "/releases/" in endpoint:
        print(release(int(endpoint.rsplit("/", 1)[1]))["tag_name"])
        save()
if args[:3] == ["api", "-X", "DELETE"]:
    path = args[3]
    if "/git/refs/tags/" in path:
        tag = path.rsplit("/", 1)[1]
        if tag not in state["tags"]:
            save(1)
        state["tags"].remove(tag)
        save()
    rid = int(path.rsplit("/", 1)[1])
    state["releases"] = [r for r in state["releases"] if r["id"] != rid]
    save()
if args[:3] == ["api", "-X", "PATCH"]:
    r = release(int(args[3].rsplit("/", 1)[1]))
    patch = fields(args[4:])
    if "publish" in fail and patch.get("draft") is False:
        save(1)
    if (
        "publish_403_sha" in fail
        and patch.get("draft") is False
        and patch.get("target_commitish") != default_branch
    ):
        deny_403()
    if "retag" in fail and patch.get("tag_name") == "nightly":
        save(1)
    if (
        "retag_fail_then_403_on_3rd" in fail
        and patch.get("tag_name") == "nightly"
    ):
        retag_attempts = sum("-f tag_name=nightly" in c for c in state["log"])
        if retag_attempts <= 2:
            save(1)
        if retag_attempts == 3 and patch.get("target_commitish") != default_branch:
            deny_403()
    if (
        "retag_403_sha" in fail
        and patch.get("tag_name") == "nightly"
        and patch.get("target_commitish") != default_branch
    ):
        deny_403()
    if "stale" in fail and "tag_name" in patch:
        r.setdefault("listed_tag", r["tag_name"])
    r.update({k: v for k, v in patch.items() if k in ("tag_name", "draft", "target_commitish")})
    if not r["draft"] and r["tag_name"] not in state["tags"]:
        state["tags"].append(r["tag_name"])
    save()
if args[:2] == ["release", "create"]:
    target = option_value(args, "--target") or default_branch
    if "create_403_always" in fail:
        deny_403()
    if "create_403_sha" in fail and target != default_branch:
        deny_403()
    state["next_id"] += 1
    # gh leaves a draft behind when an asset upload fails.
    state["releases"].append(
        {
            "id": state["next_id"],
            "tag_name": args[2],
            "draft": "--draft" in args,
            "target_commitish": target,
        }
    )
    save(1 if "upload" in fail else 0)
if args[:2] == ["release", "view"]:
    save(0 if any(r["tag_name"] == args[2] for r in state["releases"]) else 1)
if args[:2] == ["release", "delete"]:
    state["releases"] = [r for r in state["releases"] if r["tag_name"] != args[2]]
    if "--cleanup-tag" in args and args[2] in state["tags"]:
        state["tags"].remove(args[2])
    save()
print("fake gh: unexpected call: " + " ".join(args), file=sys.stderr)
save(3)
'''

OLD_NIGHTLY = {"id": 1, "tag_name": "nightly", "draft": False}


def _bash() -> str | None:
    if os.name == "nt":
        # System32\bash.exe is WSL, which cannot run this Windows Python.
        git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        return str(git_bash) if git_bash.is_file() else None
    return shutil.which("bash")


def _run_nightly_step(
    tmp_path: Path,
    step_name: str,
    releases: list[dict],
    fail: str = "",
    workflow_trees: dict[str, str] | None = None,
    default_branch: str = "main",
) -> tuple[subprocess.CompletedProcess[str], dict]:
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    script = _step(_load(), "nightly", step_name)["run"]
    (tmp_path / "publish.sh").write_text(
        script.replace("${{ github.sha }}", "abc123"), encoding="utf-8", newline="\n"
    )
    (tmp_path / "fake_gh.py").write_text(_FAKE_GH, encoding="utf-8")
    (tmp_path / "release").mkdir()
    (tmp_path / "release" / "app.zip").write_bytes(b"x")
    state = {
        "releases": releases,
        "tags": [r["tag_name"] for r in releases if not r["draft"]],
        "next_id": 100,
        "log": [],
        "default_branch": default_branch,
        "workflow_trees": workflow_trees or {},
    }
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    python = Path(sys.executable).as_posix()
    fake = (tmp_path / "fake_gh.py").as_posix()
    # A function wins over any real gh on PATH; sleep is skipped to keep retries fast.
    (tmp_path / "env.sh").write_text(
        f'gh() {{ "{python}" "{fake}" "$@"; }}\nsleep() {{ :; }}\n',
        encoding="utf-8",
        newline="\n",
    )
    env = {
        **os.environ,
        # Prevent Git Bash (MSYS2) on Windows from rewriting colon-containing API
        # paths such as `trees/<sha>:.github/workflows` before invoking python.exe.
        "MSYS_NO_PATHCONV": "1",
        "MSYS2_ARG_CONV_EXCL": "*",
        "BASH_ENV": (tmp_path / "env.sh").as_posix(),
        "FAKE_GH_STATE": state_path.as_posix(),
        "FAKE_GH_FAIL": fail,
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": "abc123",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_EVENT_NAME": "schedule",
        "RELEASE_VERSION": "20261030-abc123",
        "REQUESTED_SKIP_SIGNING": "",
    }
    result = subprocess.run(
        [bash, "publish.sh"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120
    )
    assert "unexpected call" not in result.stderr, result.stderr
    return result, json.loads(state_path.read_text(encoding="utf-8"))


def _publish(
    tmp_path: Path,
    releases: list[dict],
    fail: str = "",
    workflow_trees: dict[str, str] | None = None,
    default_branch: str = "main",
) -> tuple[int, dict]:
    result, state = _run_nightly_step(
        tmp_path,
        "Create nightly release",
        releases,
        fail=fail,
        workflow_trees=workflow_trees,
        default_branch=default_branch,
    )
    return result.returncode, state


def _publish_windows(
    tmp_path: Path,
    releases: list[dict],
    fail: str = "",
    workflow_trees: dict[str, str] | None = None,
    default_branch: str = "main",
) -> tuple[int, dict]:
    result, state = _run_nightly_step(
        tmp_path,
        "Create or update Windows nightly release",
        releases,
        fail=fail,
        workflow_trees=workflow_trees,
        default_branch=default_branch,
    )
    return result.returncode, state


def _tags(state: dict) -> set[str]:
    return {r["tag_name"] for r in state["releases"]}


def test_successful_publish_replaces_old_nightly_and_cleans_staging(tmp_path: Path) -> None:
    leftovers = [
        {"id": 50, "tag_name": "nightly-staging-5-1", "draft": True},
        # Published by an earlier run whose final retag failed.
        {"id": 60, "tag_name": "nightly-staging-6-1", "draft": False},
    ]
    code, state = _publish(tmp_path, [OLD_NIGHTLY, *leftovers])

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "abc123"}
    ]
    assert state["tags"] == ["nightly"]


def test_cleanup_with_stale_release_list_keeps_new_nightly(tmp_path: Path) -> None:
    # Right after the retag, the list endpoint may still show the new release under
    # its staging tag; the cleanup must not mistake it for a leftover.
    leftover = {"id": 60, "tag_name": "nightly-staging-6-1", "draft": False}
    code, state = _publish(tmp_path, [OLD_NIGHTLY, leftover], fail="stale")

    assert code == 0
    assert [(r["id"], r["tag_name"], r["draft"]) for r in state["releases"]] == [
        (101, "nightly", False)
    ]
    assert "nightly" in state["tags"]
    assert not any(call == "api -X DELETE repos/owner/repo/releases/101" for call in state["log"])


def test_successful_publish_without_previous_nightly(tmp_path: Path) -> None:
    code, state = _publish(tmp_path, [])

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "abc123"}
    ]


@pytest.mark.parametrize("fail", ["upload", "publish"])
def test_failure_before_replacing_keeps_old_nightly(tmp_path: Path, fail: str) -> None:
    code, state = _publish(tmp_path, [OLD_NIGHTLY], fail=fail)

    assert code != 0
    assert state["releases"] == [OLD_NIGHTLY]
    assert not any("release delete nightly" in call for call in state["log"])


def test_retag_failure_leaves_a_published_staging_release(tmp_path: Path) -> None:
    code, state = _publish(tmp_path, [OLD_NIGHTLY], fail="retag")

    assert code != 0
    assert state["releases"] == [
        {
            "id": 101,
            "tag_name": "nightly-staging-7-1",
            "draft": False,
            "target_commitish": "abc123",
        }
    ]
    assert sum("-f tag_name=nightly" in call for call in state["log"]) == 3


def test_release_listing_failure_never_widens_deletion(tmp_path: Path) -> None:
    leftovers = [
        {"id": 50, "tag_name": "nightly-staging-5-1", "draft": True},
        {"id": 60, "tag_name": "nightly-staging-6-1", "draft": False},
    ]
    code, state = _publish(tmp_path, [OLD_NIGHTLY, *leftovers], fail="list")

    assert code != 0
    assert OLD_NIGHTLY in state["releases"]
    assert all(r in state["releases"] for r in leftovers)
    assert not any(call.startswith("api -X DELETE") for call in state["log"])


def test_later_failed_run_keeps_the_only_published_staging_release(tmp_path: Path) -> None:
    # The state a retag failure leaves behind: no nightly, only the staging release.
    stranded = {"id": 60, "tag_name": "nightly-staging-6-1", "draft": False}
    for fail in ("upload", "publish", "retag"):
        run_dir = tmp_path / fail
        run_dir.mkdir()
        code, state = _publish(run_dir, [dict(stranded)], fail=fail)

        assert code != 0
        assert stranded in state["releases"], fail


def test_workflow_drift_switches_target_to_default_branch_before_upload(tmp_path: Path) -> None:
    code, state = _publish(
        tmp_path,
        [OLD_NIGHTLY],
        fail="create_403_sha,publish_403_sha,retag_403_sha",
        workflow_trees={"abc123": "tree-old", "main": "tree-new"},
    )

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    assert sum(call.startswith("release create ") for call in state["log"]) == 1


def test_step1_403_falls_back_to_default_branch_when_tree_check_misses(tmp_path: Path) -> None:
    code, state = _publish(
        tmp_path,
        [OLD_NIGHTLY],
        fail="tree_error,create_403_sha",
    )

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    assert sum(call.startswith("release create ") for call in state["log"]) == 2


def test_step1_403_on_default_branch_does_not_retry_and_keeps_old_nightly(tmp_path: Path) -> None:
    code, state = _publish(
        tmp_path,
        [OLD_NIGHTLY],
        fail="create_403_always",
        workflow_trees={"abc123": "tree-old", "main": "tree-new"},
    )

    assert code != 0
    assert state["releases"] == [OLD_NIGHTLY]
    assert sum(call.startswith("release create ") for call in state["log"]) == 1
    assert not any("release delete nightly" in call for call in state["log"])


def test_step2_publish_403_falls_back_to_default_branch_without_reuploading(tmp_path: Path) -> None:
    code, state = _publish(
        tmp_path,
        [OLD_NIGHTLY],
        fail="publish_403_sha",
    )

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    assert sum(call.startswith("release create ") for call in state["log"]) == 1
    assert sum("-F draft=false" in call for call in state["log"]) == 2


def test_step4_retag_403_falls_back_to_default_branch_on_retry(tmp_path: Path) -> None:
    code, state = _publish(
        tmp_path,
        [OLD_NIGHTLY],
        fail="retag_403_sha",
    )

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    assert sum("-f tag_name=nightly" in call for call in state["log"]) == 2


def test_step4_retag_403_on_final_attempt_still_retries_default_branch(tmp_path: Path) -> None:
    code, state = _publish(
        tmp_path,
        [OLD_NIGHTLY],
        fail="retag_fail_then_403_on_3rd",
    )

    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    retag_calls = [call for call in state["log"] if "-f tag_name=nightly" in call]
    assert len(retag_calls) == 4
    assert "-f target_commitish=main" in retag_calls[-1]


def test_windows_only_initial_create_falls_back_to_default_branch(tmp_path: Path) -> None:
    drift_dir = tmp_path / "drift"
    drift_dir.mkdir()
    code, state = _publish_windows(
        drift_dir,
        [],
        fail="create_403_sha",
        workflow_trees={"abc123": "tree-old", "main": "tree-new"},
    )
    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    assert sum(call.startswith("release create ") for call in state["log"]) == 1

    fallback_dir = tmp_path / "fallback"
    fallback_dir.mkdir()
    code, state = _publish_windows(
        fallback_dir,
        [],
        fail="tree_error,create_403_sha",
    )
    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "main"}
    ]
    assert sum(call.startswith("release create ") for call in state["log"]) == 2

    exact_dir = tmp_path / "exact"
    exact_dir.mkdir()
    code, state = _publish_windows(exact_dir, [])
    assert code == 0
    assert state["releases"] == [
        {"id": 101, "tag_name": "nightly", "draft": False, "target_commitish": "abc123"}
    ]


# --- Behavioural tests: run the real "Verify required platform artifacts" script ---


def _populate_artifact(artifacts_root: Path, artifact_name: str) -> None:
    artifact_dir = artifacts_root / artifact_name
    artifact_dir.mkdir(parents=True, exist_ok=True)
    if artifact_name.startswith("python-backend-"):
        filename = "projectneko_server.exe" if artifact_name.endswith("-win") else "python-backend.tar.gz"
        (artifact_dir / filename).write_bytes(b"backend")
        return
    if artifact_name.startswith("desktop-win"):
        (artifact_dir / "N.E.K.O_0.0.0_win.zip").write_bytes(b"zip")
        (artifact_dir / "N.E.K.O_0.0.0_win_manifest.json").write_text("{}", encoding="utf-8")
    elif artifact_name.startswith("desktop-mac"):
        suffix = "mac_arm64" if "arm64" in artifact_name else "mac_x64"
        (artifact_dir / f"N.E.K.O_0.0.0_{suffix}.tar.gz").write_bytes(b"tgz")
        (artifact_dir / f"N.E.K.O_0.0.0_{suffix}_manifest.json").write_text("{}", encoding="utf-8")
    else:
        (artifact_dir / "N.E.K.O_0.0.0_linux_x64.AppImage").write_bytes(b"appimage")
        (artifact_dir / "N.E.K.O_0.0.0_linux_x64_manifest.json").write_text("{}", encoding="utf-8")


def _run_verify_artifacts(tmp_path: Path, windows_only: bool) -> subprocess.CompletedProcess[str]:
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    script = _step(_load(), "nightly", "Verify required platform artifacts")["run"]
    script_path = tmp_path / "verify_artifacts.sh"
    script_path.write_text(script, encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "WINDOWS_ONLY": "true" if windows_only else "false",
    }
    return subprocess.run(
        [bash, str(script_path)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_verify_required_artifacts_matches_full_and_windows_matrices(tmp_path: Path) -> None:
    """Every non-experimental matrix leg must be enforced by the artifact gate."""
    workflow = _load()
    win_py, full_py = _matrix_branches(workflow, "build-python")
    win_el, full_el = _matrix_branches(workflow, "build-electron")

    for label, windows_only, py_entries, el_entries in (
        ("full", False, full_py, full_el),
        ("windows_only", True, win_py, win_el),
    ):
        required = [
            entry["artifact_name"]
            for entry in (*py_entries, *el_entries)
            if not entry.get("experimental")
        ]
        # All required artifacts present -> passes even without optional experimental dirs.
        ok_dir = tmp_path / f"{label}_ok"
        for name in required:
            _populate_artifact(ok_dir / "artifacts", name)
        ok_result = _run_verify_artifacts(ok_dir, windows_only=windows_only)
        assert ok_result.returncode == 0, ok_result.stdout + ok_result.stderr

        # Missing any single required matrix artifact -> fails before release is touched.
        for omitted in required:
            miss_dir = tmp_path / f"{label}_missing_{omitted}"
            for name in required:
                if name != omitted:
                    _populate_artifact(miss_dir / "artifacts", name)
            miss_result = _run_verify_artifacts(miss_dir, windows_only=windows_only)
            assert miss_result.returncode != 0, (
                f"{label} artifact verification unexpectedly passed without {omitted}"
            )
            assert omitted in miss_result.stdout


def test_verify_required_artifacts_rejects_empty_or_incomplete_desktop_dirs(tmp_path: Path) -> None:
    """Reject empty dirs, zero-byte files, or desktop artifacts missing manifest/archive."""
    workflow = _load()
    _, full_py = _matrix_branches(workflow, "build-python")
    _, full_el = _matrix_branches(workflow, "build-electron")
    required = [
        entry["artifact_name"]
        for entry in (*full_py, *full_el)
        if not entry.get("experimental")
    ]

    def _seed(case_dir: Path) -> Path:
        artifacts = case_dir / "artifacts"
        for name in required:
            _populate_artifact(artifacts, name)
        return artifacts

    # 1. Zero-byte backend file.
    case1 = tmp_path / "zero_backend"
    artifacts1 = _seed(case1)
    (artifacts1 / "python-backend-mac-arm64" / "python-backend.tar.gz").write_bytes(b"")
    assert _run_verify_artifacts(case1, windows_only=False).returncode != 0

    # 2. Desktop dir missing Portable manifest.
    case2 = tmp_path / "no_manifest"
    artifacts2 = _seed(case2)
    (artifacts2 / "desktop-mac-arm64" / "N.E.K.O_0.0.0_mac_arm64_manifest.json").unlink()
    assert _run_verify_artifacts(case2, windows_only=False).returncode != 0

    # 3. Desktop dir missing installer/archive payload.
    case3 = tmp_path / "no_archive"
    artifacts3 = _seed(case3)
    (artifacts3 / "desktop-mac-arm64" / "N.E.K.O_0.0.0_mac_arm64.tar.gz").unlink()
    assert _run_verify_artifacts(case3, windows_only=False).returncode != 0

    # 4. Empty desktop dir.
    case4 = tmp_path / "empty_desktop"
    artifacts4 = _seed(case4)
    for child in (artifacts4 / "desktop-mac-arm64").iterdir():
        child.unlink()
    assert _run_verify_artifacts(case4, windows_only=False).returncode != 0
