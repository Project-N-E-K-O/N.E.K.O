"""Security contract and behavioral tests for Dockerfiles, entrypoint.sh, and Nginx templates."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.docker_nginx import VARIANTS, official_server_block


ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = (
    ROOT / "docker" / "Dockerfile",
    ROOT / "docker" / "Dockerfile.full",
    ROOT / "local_server" / "survey_server" / "Dockerfile",
    ROOT / "local_server" / "telemetry_server" / "Dockerfile",
)
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
_SHA256_IMAGE_RE = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")


def test_all_dockerfiles_pin_external_images_to_sha256_digests() -> None:
    """C10-005: Every external FROM / COPY --from image reference must pin @sha256:..."""
    for dockerfile in DOCKERFILES:
        text = dockerfile.read_text(encoding="utf-8")
        internal_stages: set[str] = set()
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            from_match = re.match(r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", stripped, re.IGNORECASE)
            if from_match:
                image_ref, stage_name = from_match.groups()
                assert _SHA256_IMAGE_RE.match(image_ref), (
                    f"{dockerfile.relative_to(ROOT)}: unpinned FROM image {image_ref!r}"
                )
                if stage_name:
                    internal_stages.add(stage_name)
                continue
            copy_match = re.match(r"^COPY\s+.*--from=(\S+)", stripped, re.IGNORECASE)
            if copy_match:
                source_ref = copy_match.group(1)
                if source_ref in internal_stages:
                    continue
                assert _SHA256_IMAGE_RE.match(source_ref), (
                    f"{dockerfile.relative_to(ROOT)}: unpinned COPY --from image {source_ref!r}"
                )


def test_production_docker_builds_and_entrypoint_omit_dev_dependencies() -> None:
    """C10-005: Dockerfiles and runtime uv sync must use --no-dev by default."""
    for rel in ("docker/Dockerfile", "docker/Dockerfile.full"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "uv sync --frozen --no-dev" in text, f"{rel} must pass --no-dev to uv sync"
        assert "ENV UV_NO_SYNC=1" in text, f"{rel} must default runtime `uv run` to --no-sync"
        assert text.index("uv sync --frozen --no-dev") < text.index("ENV UV_NO_SYNC=1")

    for doc_rel in (
        "docker/README_Docker.md",
        "docs/deployment/docker.md",
        "docs/zh-CN/deployment/docker.md",
        "docs/ja/deployment/docker.md",
        "docs/design/security/community-remote-access.md",
    ):
        doc_text = (ROOT / doc_rel).read_text(encoding="utf-8")
        assert "docker compose exec --user neko -w /app neko-main uv run --no-sync python -m utils.instance_access" in doc_text, (
            f"{doc_rel} must invoke utils.instance_access with --no-sync in production containers"
        )
        assert "neko-main uv run python -m utils.instance_access" not in doc_text, (
            f"{doc_rel} must not invoke plain `uv run` inside --no-dev containers"
        )

    entrypoint = ENTRYPOINT.read_text(encoding="utf-8")
    setup_deps_block = entrypoint.split("setup_dependencies()", 1)[1].split("\n}\n", 1)[0]
    assert "uv_dev_args=(--no-dev)" in setup_deps_block
    assert 'uv sync --locked "${uv_dev_args[@]' in setup_deps_block
    assert 'uv sync "${uv_dev_args[@]' in setup_deps_block


def _run_entrypoint_bash(
    script_body: str,
    env_overrides: dict[str, str],
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    bash_bin = shutil.which("bash")
    if not bash_bin:
        pytest.skip("bash is required")
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    env.update(env_overrides)
    full_script = (
        "set -euo pipefail\n"
        "umask 022\n"
        f'source "{ENTRYPOINT.as_posix()}"\n'
        f"{script_body}\n"
    )
    return subprocess.run(
        [bash_bin, "-c", full_script],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _assert_posix_mode_0600(path: Path) -> None:
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_entrypoint_setup_configuration_and_migration_enforce_0600_mode(tmp_path: Path) -> None:
    """F0106: core_config.json must be created atomically with 0600 and tightened if already 0644."""
    storage_root = tmp_path / "neko-home"
    core_config = storage_root / "config" / "core_config.json"

    base_env = {
        "NGINX_TEMPLATE_DIR": str(ROOT / "docker" / "nginx"),
        "NEKO_STORAGE_SELECTED_ROOT": str(storage_root),
        "NEKO_CORE_API_KEY": "secret-core-key",
        "NEKO_MCP_TOKEN": "secret-mcp-token",
        "NEKO_MAIN_SERVER_PORT": "48911",
        "NGINX_PORT": "80",
        "NGINX_SSL_PORT": "443",
        "SSL_DOMAIN": "localhost",
        "SSL_DAYS": "365",
        "DISABLE_SSL": "1",
        "AUTO_REGENERATE_CERT": "0",
        "NGINX_AUTO_RELOAD": "0",
    }

    # (a) Fresh creation under umask 022 produces 0600.
    _run_entrypoint_bash("setup_configuration", base_env)
    assert core_config.is_file()
    _assert_posix_mode_0600(core_config)
    assert json.loads(core_config.read_text(encoding="utf-8"))["coreApiKey"] == "secret-core-key"

    # (b) Pre-existing 0644 + NEKO_FORCE_ENV_UPDATE=1 updates content and sets 0600.
    core_config.chmod(0o644)
    _run_entrypoint_bash(
        "setup_configuration",
        {**base_env, "NEKO_FORCE_ENV_UPDATE": "1", "NEKO_CORE_API_KEY": "rotated-key"},
    )
    _assert_posix_mode_0600(core_config)
    assert json.loads(core_config.read_text(encoding="utf-8"))["coreApiKey"] == "rotated-key"

    # (c) Pre-existing 0644 without NEKO_FORCE_ENV_UPDATE preserves content and tightens to 0600.
    core_config.chmod(0o644)
    _run_entrypoint_bash(
        "setup_configuration",
        {**base_env, "NEKO_CORE_API_KEY": "ignored-key"},
    )
    _assert_posix_mode_0600(core_config)
    assert json.loads(core_config.read_text(encoding="utf-8"))["coreApiKey"] == "rotated-key"

    # (d) migrate_legacy_bootstrap_config from 0644 legacy file yields 0600 runtime config.
    legacy_file = tmp_path / "legacy" / "core_config.json"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text('{"coreApiKey": "legacy-key"}\n', encoding="utf-8")
    legacy_file.chmod(0o644)
    migrated_root = tmp_path / "migrated-home"
    migrated_config = migrated_root / "config" / "core_config.json"

    _run_entrypoint_bash(
        "migrate_legacy_bootstrap_config",
        {
            **base_env,
            "NEKO_STORAGE_SELECTED_ROOT": str(migrated_root),
            "NEKO_LEGACY_CONFIG_FILE": str(legacy_file),
        },
    )
    assert migrated_config.is_file()
    _assert_posix_mode_0600(migrated_config)
    assert json.loads(migrated_config.read_text(encoding="utf-8"))["coreApiKey"] == "legacy-key"


def test_entrypoint_sets_neko_ownership_before_0600_when_running_as_root(tmp_path: Path) -> None:
    """F0106: under UID 0 (including custom NEKO_STORAGE_SELECTED_ROOT), chown -h 1000:1000 must precede chmod 600."""
    storage_root = tmp_path / "custom-root"
    core_config = storage_root / "config" / "core_config.json"
    call_log = tmp_path / "calls.log"
    base_env = {
        "NGINX_TEMPLATE_DIR": str(ROOT / "docker" / "nginx"),
        "NEKO_STORAGE_SELECTED_ROOT": storage_root.as_posix(),
        "NEKO_CORE_API_KEY": "secret-core-key",
        "NEKO_MCP_TOKEN": "secret-mcp-token",
        "NEKO_MAIN_SERVER_PORT": "48911",
        "NGINX_PORT": "80",
        "NGINX_SSL_PORT": "443",
        "SSL_DOMAIN": "localhost",
        "SSL_DAYS": "365",
        "DISABLE_SSL": "1",
        "AUTO_REGENERATE_CERT": "0",
        "NGINX_AUTO_RELOAD": "0",
        "MOCK_CALL_LOG": call_log.as_posix(),
    }
    mock_prelude = (
        'id() { if [ "${1:-}" = "-u" ]; then echo 0; else command id "$@"; fi; }\n'
        'chown() { printf "chown %s\\n" "$*" >> "$MOCK_CALL_LOG"; [ "${MOCK_CHOWN_FAIL:-0}" != "1" ]; }\n'
        'chmod() { printf "chmod %s\\n" "$*" >> "$MOCK_CALL_LOG"; [ "${MOCK_CHMOD_FAIL:-0}" != "1" ] && command chmod "$@"; }\n'
    )

    # 1. Fresh creation, force update, and existing-file update all chown -h 1000:1000 before chmod 600.
    for extra_env in (
        {},
        {"NEKO_FORCE_ENV_UPDATE": "1", "NEKO_CORE_API_KEY": "rotated-key"},
        {"NEKO_CORE_API_KEY": "ignored-key"},
    ):
        call_log.write_text("", encoding="utf-8")
        _run_entrypoint_bash(mock_prelude + "setup_configuration", {**base_env, **extra_env})
        calls = call_log.read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2, calls
        assert calls[0].startswith("chown -h 1000:1000 "), calls
        assert calls[1].startswith("chmod 600 "), calls
    assert core_config.is_file()
    assert json.loads(core_config.read_text(encoding="utf-8"))["coreApiKey"] == "rotated-key"

    # 2. If chown fails on an existing file under root, chmod 600 must NOT be applied,
    # and a warning must be emitted without failing startup (read-only bind mounts).
    call_log.write_text("", encoding="utf-8")
    res_existing_chown_fail = _run_entrypoint_bash(
        mock_prelude + "setup_configuration",
        {**base_env, "MOCK_CHOWN_FAIL": "1"},
    )
    calls = call_log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1 and calls[0].startswith("chown -h 1000:1000 "), calls
    chown_fail_output = res_existing_chown_fail.stdout + res_existing_chown_fail.stderr
    assert "Failed to set ownership on existing configuration file" in chown_fail_output
    assert core_config.as_posix() in chown_fail_output

    # 2b. If chmod fails on an existing file under root, warn clearly and keep startup non-fatal.
    call_log.write_text("", encoding="utf-8")
    res_existing_chmod_fail = _run_entrypoint_bash(
        mock_prelude + "setup_configuration",
        {**base_env, "MOCK_CHMOD_FAIL": "1"},
    )
    calls = call_log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and calls[0].startswith("chown -h 1000:1000 ") and calls[1].startswith("chmod 600 "), calls
    chmod_fail_output = res_existing_chmod_fail.stdout + res_existing_chmod_fail.stderr
    assert "Failed to tighten permissions to 600 on existing configuration file" in chmod_fail_output
    assert core_config.as_posix() in chmod_fail_output

    # 3. If chown fails on fresh creation under root, setup_configuration fails and cleans temp file.
    fail_root = tmp_path / "fail-root"
    call_log.write_text("", encoding="utf-8")
    res = _run_entrypoint_bash(
        mock_prelude + "setup_configuration",
        {**base_env, "NEKO_STORAGE_SELECTED_ROOT": fail_root.as_posix(), "MOCK_CHOWN_FAIL": "1"},
        check=False,
    )
    assert res.returncode != 0
    assert not (fail_root / "config" / "core_config.json").exists()
    assert not list((fail_root / "config").glob(".core_config.json.*"))
    calls = call_log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1 and calls[0].startswith("chown -h 1000:1000 "), calls

    # 4. Legacy migration under root: chown -h 1000:1000 precedes chmod 600, and chown failure cleans temp file.
    legacy_file = tmp_path / "legacy-root" / "core_config.json"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text('{"coreApiKey": "legacy-key"}\n', encoding="utf-8")
    migrated_root = tmp_path / "migrated-root"
    call_log.write_text("", encoding="utf-8")
    _run_entrypoint_bash(
        mock_prelude + "migrate_legacy_bootstrap_config",
        {
            **base_env,
            "NEKO_STORAGE_SELECTED_ROOT": migrated_root.as_posix(),
            "NEKO_LEGACY_CONFIG_FILE": legacy_file.as_posix(),
        },
    )
    calls = call_log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and calls[0].startswith("chown -h 1000:1000 ") and calls[1].startswith("chmod 600 "), calls
    assert (migrated_root / "config" / "core_config.json").is_file()

    migrated_fail_root = tmp_path / "migrated-fail-root"
    res_mig_fail = _run_entrypoint_bash(
        mock_prelude + "migrate_legacy_bootstrap_config",
        {
            **base_env,
            "NEKO_STORAGE_SELECTED_ROOT": migrated_fail_root.as_posix(),
            "NEKO_LEGACY_CONFIG_FILE": legacy_file.as_posix(),
            "MOCK_CHOWN_FAIL": "1",
        },
        check=False,
    )
    assert res_mig_fail.returncode != 0
    assert not (migrated_fail_root / "config" / "core_config.json").exists()
    assert not list((migrated_fail_root / "config").glob(".core_config.json.*"))


def _extract_location_block(rendered: str, header: str) -> str:
    pattern = re.compile(rf"^\s*{re.escape(header)}\s*\{{(.*?)^\s*\}}", re.MULTILINE | re.DOTALL)
    match = pattern.search(rendered)
    assert match is not None, f"Missing location block {header!r}"
    return match.group(1)


@pytest.mark.parametrize("variant", VARIANTS)
def test_nginx_rendered_server_enforces_bounded_bodies_and_streaming_proxy(variant: str) -> None:
    """F0561: Rendered Nginx config must reject unbounded bodies, disable request buffering, and enforce HTTP/1.1."""
    rendered = official_server_block(variant)
    assert "client_max_body_size 0;" not in rendered
    assert "client_max_body_size 2g;" in rendered
    assert "proxy_request_buffering off;" in rendered

    for jukebox_route in (
        "location = /api/jukebox/import",
        "location = /api/jukebox/pack-folder",
        "location = /api/jukebox/songs",
        "location = /api/jukebox/actions",
    ):
        jukebox_block = _extract_location_block(rendered, jukebox_route)
        assert "client_max_body_size 11g;" in jukebox_block
        assert "proxy_pass http://127.0.0.1:" in jukebox_block
        assert "proxy_http_version 1.1;" in jukebox_block

    csrf_block = _extract_location_block(rendered, "location = /security/csrf-token")
    assert "client_max_body_size 64k;" in csrf_block
    assert "proxy_http_version 1.1;" in csrf_block

    for prefix in ("/memory/", "/agent/"):
        block = _extract_location_block(rendered, f"location {prefix}")
        assert "client_max_body_size 32m;" in block
        assert "proxy_http_version 1.1;" in block

    # Every proxied location in the rendered server block must use HTTP/1.1.
    location_blocks = re.findall(r"^\s*location\b[^{]*\{(.*?)^\s*\}", rendered, re.MULTILINE | re.DOTALL)
    assert location_blocks
    for block in location_blocks:
        if "proxy_pass " in block:
            assert "proxy_http_version 1.1;" in block
