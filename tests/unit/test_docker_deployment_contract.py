"""Contract tests for the Docker deployment surface.

Every assertion here pins something that fails *silently* at deploy time:

  * .env never reaching the container -> a configured API key stays unconfigured
  * a port changed on one side only -> the reverse proxy hits the old port (502)
  * a malformed healthcheck -> the probe is never healthy and an orchestrator
    keeps restarting a perfectly healthy container
  * a build-identity ENV placed too early -> every commit invalidates all the
    heavy layers below it
  * a wrong .dockerignore ordering -> docs the runtime reads fall back to
    built-in stubs without any error

See docker/README_Docker.md for the deployment contract itself.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker" / "docker-compose.yml"
SERVICE = "neko-main"
DOCKERFILES = ("Dockerfile", "Dockerfile.full")
BUILD_WORKFLOW = ROOT / ".github" / "workflows" / "docker-multi-arch.yml"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def _service() -> dict:
    return _compose()["services"][SERVICE]


def test_dotenv_actually_reaches_the_container():
    # Compose 默认只把 .env 用于 ${} 插值：没有被 environment / env_file 引用的
    # 变量不会进容器。API Key 就属于这一类，症状是"按文档配了却显示未配置"。
    env_file = _service()["env_file"]
    assert env_file, "compose 没有 env_file，.env 里的 API Key 不会进容器"
    entries = env_file if isinstance(env_file, list) else [env_file]
    paths = []
    for entry in entries:
        paths.append(entry if isinstance(entry, str) else entry.get("path"))
    assert ".env" in paths, f"env_file 未指向 .env：{paths}"
    # required: false 让尚未创建 .env 的部署照常启动（否则 compose 直接报错）
    for entry in entries:
        if isinstance(entry, dict) and entry.get("path") == ".env":
            assert entry.get("required") is False, "env_file .env 必须 required: false"


def test_service_ports_are_forwarded_so_nginx_and_backends_agree():
    # 这三个端口同时决定"服务绑哪里"和"nginx 转发到哪"。只透传一部分会让
    # 反代打旧端口 —— 表现是 /memory/ /agent/ 502，很难查。
    env = _service()["environment"]
    keys = {item.split("=", 1)[0] for item in env if isinstance(item, str)}
    for key in (
        "NEKO_MEMORY_SERVER_PORT",
        "NEKO_TOOL_SERVER_PORT",
        "NEKO_USER_PLUGIN_SERVER_PORT",
    ):
        assert key in keys, f"{key} 没有透传：改了它 nginx 与后端会不一致"


def test_healthcheck_probes_backends_from_inside_the_container():
    healthcheck = _service()["healthcheck"]
    command = " ".join(healthcheck["test"])
    # 必须走容器内回环：从宿主打 /health 会撞实例门禁拿 401，探针永远不健康。
    assert "127.0.0.1" in command, "健康检查没有走容器内回环"
    for var in (
        "NEKO_MAIN_SERVER_PORT",
        "NEKO_MEMORY_SERVER_PORT",
        "NEKO_TOOL_SERVER_PORT",
    ):
        assert var in command, f"健康检查漏了 {var}：只探主服务发现不了「半死」"
    # $$ 是 Compose 转义：写成 $ 会被 Compose 在解析阶段吃掉
    assert "$$" in command, "shell 变量没有用 $$ 转义，会被 Compose 插值"
    assert healthcheck.get("start_period"), "缺少 start_period：启动期会被误判不健康"
    assert "healthcheck" in COMPOSE.read_text(encoding="utf-8")


def test_compose_is_parameterised_for_multiple_instances():
    # 中枢要常驻，且一个宿主可能跑多个实例：容器名 / 路径 / 宿主端口必须可覆盖，
    # 否则第二个实例会直接撞车。
    service = _service()
    assert "${NEKO_CONTAINER_NAME:-" in service["container_name"]
    volumes = " ".join(service["volumes"])
    assert "${NEKO_HOME_DIR:-" in volumes, "数据目录不可覆盖，多实例会共用同一份数据"
    assert "${NEKO_LOGS_DIR:-" in volumes
    ports = " ".join(service["ports"])
    assert "${NEKO_HTTP_PORT:-" in ports and "${NEKO_HTTPS_PORT:-" in ports


def test_build_identity_is_injected_after_the_heavy_layers():
    for name in DOCKERFILES:
        text = (ROOT / "docker" / name).read_text(encoding="utf-8")
        assert "ARG NEKO_BUILD_VERSION" in text, name
        assert "ARG NEKO_BUILD_REVISION" in text, name
        assert "ENV NEKO_BUILD_VERSION=" in text, name
        # ENV 的值每个 commit 都变。放在重活之前会让 apt / uv sync / 模型资产
        # 每次构建全量失效；必须排在这些步骤之后。
        heavy = text.index("uv sync --frozen")
        identity = text.index("ENV NEKO_BUILD_VERSION=")
        assert identity > heavy, f"{name}: 构建身份 ENV 排在重活之前，会让缓存全废"


def test_ci_passes_build_identity_to_both_images():
    workflow = BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert workflow.count("NEKO_BUILD_VERSION=") == 2, "两个 build 步骤都要传版本"
    assert workflow.count("NEKO_BUILD_REVISION=") == 2, "两个 build 步骤都要传 revision"


def test_backup_inventory_covers_every_persistent_storage_root():
    """The backup inventory must cover every persistent dir storage_roots declares.

    Missing one entry means the script reports success while a whole class of
    user assets disappears on restore (character cards, Live2D / VRM / MMD
    models, workshop packs, card faces, ...).

    The first version of the inventory spelled character_cards as "characters",
    dropped the leading dot from .cloudsave_staging, and missed live2d, workshop,
    vrm and three more -- and the regression test of the time encoded the same
    wrong assumptions, so everything was green. Comparing the two files
    statically turns that drift into a CI failure.
    """
    from utils.storage.migration import MIGRATED_RUNTIME_ENTRY_NAMES

    roots = (ROOT / "utils" / "config_manager" / "storage_roots.py").read_text(
        encoding="utf-8"
    )
    declared = set(re.findall(r'self\.\w+_dir = self\.app_docs_dir / "([^"]+)"', roots))
    declared |= set(re.findall(r'return self\.anchor_root / "([^"]+)"', roots))
    declared.add("chat_avatars")
    assert declared, "failed to parse persistent storage dirs from storage_roots.py"

    script = (ROOT / "docker" / "backup.sh").read_text(encoding="utf-8")
    block = script.split('MUST_LIST="', 1)[1].split('"', 1)[0]
    listed = {line.strip() for line in block.splitlines() if line.strip()}

    assert "nekopower" not in listed, (
        "bare 'nekopower' must NOT be in MUST_LIST (would drag in task_agents venvs and browser_profile locks)"
    )
    assert "nekoclaw" not in listed, (
        "bare 'nekoclaw' must NOT be in MUST_LIST"
    )

    missing_roots = sorted(declared - listed)
    assert not missing_roots, (
        f"backup.sh MUST_LIST missed persistent dirs: {missing_roots}"
    )

    missing_migrated = [
        entry
        for entry in MIGRATED_RUNTIME_ENTRY_NAMES
        if entry not in listed and entry.split("/", 1)[0] not in listed
    ]
    assert not missing_migrated, (
        f"backup.sh MUST_LIST missed MIGRATED_RUNTIME_ENTRY_NAMES entries: {missing_migrated}"
    )


@pytest.mark.parametrize(
    "layout", [
        "present", "absent", "parent_file", "leaf_file", "parent_link", "leaf_link",
        "linked_state_absent", "linked_state_present",
    ],
)
def test_backup_only_includes_an_owned_hobby_directory(tmp_path, layout):
    """Dry-run a private copy so neither Docker nor an operator's home is touched."""
    shell = shutil.which("sh")
    if not shell or not shutil.which("stat") or subprocess.run(
        ["stat", "-c", "%u", "."], cwd=tmp_path, capture_output=True
    ).returncode:
        pytest.skip("requires a POSIX shell and GNU stat")

    script = shutil.copy(ROOT / "docker" / "backup.sh", tmp_path)
    state = tmp_path / "neko-home" / ".local" / "share" / "N.E.K.O"
    if layout.startswith("linked_state_"):
        state.parent.mkdir(parents=True)
        (tmp_path / "neko-home" / "data").mkdir()
        try:
            state.symlink_to(Path("..") / ".." / "data", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("requires directory links")
    (state / "config").mkdir(parents=True)
    parent = state / "companion"
    hobbies = parent / "hobbies"
    if layout in ("present", "linked_state_present"):
        hobbies.mkdir(parents=True)
        (hobbies / "drawing.txt").write_text("test", encoding="utf-8")
    elif layout not in ("absent", "linked_state_absent"):
        entry = parent if layout.startswith("parent") else hobbies
        entry.parent.mkdir(exist_ok=True)
        if layout.endswith("file"):
            entry.touch()
        else:
            # Even an alias inside this synthetic home is not a direct child.
            alias = state / "alias"
            (alias / "hobbies").mkdir(parents=True)
            try:
                entry.symlink_to(alias, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("requires directory links")

    result = subprocess.run(
        [shell, script, "--dry-run"], cwd=tmp_path, capture_output=True, encoding="utf-8"
    )
    if layout in ("present", "absent", "linked_state_absent"):
        assert result.returncode == 0, result.stderr
        inventory = next(line for line in result.stdout.splitlines() if "将打包:" in line)
        assert "config" in inventory.split()
        assert "companion/hobbies.neko-kept-*" in result.stdout
        assert ("companion/hobbies" in inventory.split()) == (layout == "present")
    else:
        assert result.returncode != 0
        assert "companion/hobbies" in result.stderr
        assert "将打包:" not in result.stdout
    assert not (tmp_path / "backups").exists()


@pytest.mark.parametrize(
    "layout,area",
    [(layout, "backup") for layout in ("absent", "present", "removed", "replaced", "pending", "pending_empty", "handoff", "handoff_late")]
    + [
        (layout, area)
        for area in ("backup", "trash", "stage")
        for layout in ("published", "published_empty", "late", "unrelated", "shell")
    ],
)
def test_backup_rechecks_hobbies_before_rotation(tmp_path, layout, area):
    """Run both inventories on private files. No Docker daemon is contacted."""
    shell = shutil.which("sh")
    if not shell or not shutil.which("stat") or subprocess.run(
        ["stat", "-c", "%u", "."], cwd=tmp_path, capture_output=True
    ).returncode:
        pytest.skip("requires a POSIX shell and GNU stat")
    if b"GNU tar" not in subprocess.run(
        [shell, "-c", "tar --version"], cwd=tmp_path, capture_output=True
    ).stdout:
        pytest.skip("requires GNU tar")

    shutil.copy(ROOT / "docker" / "backup.sh", tmp_path)
    home = tmp_path / "neko-home"
    state = home / ".local" / "share" / "N.E.K.O"
    config = state / "config" / "profile.txt"
    config.parent.mkdir(parents=True)
    config.write_bytes(b"settings")
    out = tmp_path / "backups"
    out.mkdir()
    work = state / "companion" / "hobbies" / "drawing.txt"
    handoff = layout in ("handoff", "handoff_late")
    published = layout in ("published", "published_empty", "late")
    pending = published or layout in ("pending", "pending_empty")
    empty = layout in ("pending_empty", "published_empty")
    if layout not in ("absent", "unrelated", "shell"):
        work.parent.mkdir(parents=True)
        if not empty:
            work.write_bytes(b"original work")
    if layout in ("removed", "replaced") or pending or handoff:
        old = out / "neko-backup-sample-20200101T000000Z-1.tar.gz"
        with tarfile.open(old, "w:gz") as archive:
            archive.add(state, arcname=state.relative_to(home).as_posix())
        os.utime(old, (1, 1))
        before = old.read_bytes()

    tx = state / ".smtx" / "0123456789ab"
    held = tx / area / "companion"
    if pending:
        if area != "backup":
            # The target is restored but another copy is waiting to be retained.
            (tx / "backup" / "companion").mkdir(parents=True)
        held.mkdir(parents=True)
        work.parent.rename(held / ("waiting" if layout == "late" else "hobbies"))
        if published:
            work.parent.mkdir()
            work.write_bytes(b"active work")
    elif handoff:
        tx.mkdir(parents=True)
        if layout == "handoff":
            (tx / "hobby-handoff.pending").mkdir()
    elif layout == "shell":
        # Only empty ancestors remain. Even an empty hobbies directory is still held.
        held.mkdir(parents=True)
    elif layout == "unrelated":
        (held / "other").mkdir(parents=True)
        (held / "other" / "note.txt").write_bytes(b"other")

    retained = state / "companion" / "hobbies.neko-kept-123456789abc" / "manual.txt"
    retained.parent.mkdir(parents=True)
    retained.write_bytes(b"save separately")

    # The script calls inspect between inventories even with --no-stop.
    wrapper = """
        docker() {
            if [ "$LAYOUT" = handoff_late ]; then
                mkdir "$state/.smtx/0123456789ab/hobby-handoff.pending" || return 1
            fi
            if [ "$LAYOUT" = late ]; then
                held="$state/.smtx/0123456789ab/$AREA/companion"
                mv "$held/waiting" "$held/hobbies" || return 1
            fi
            if [ "$LAYOUT" = removed ] || [ "$LAYOUT" = replaced ]; then
                mv "$state/companion/hobbies" "$state/companion/parked" || return 1
            fi
            if [ "$LAYOUT" = replaced ]; then
                mkdir "$state/companion/hobbies" || return 1
                echo replacement > "$state/companion/hobbies/drawing.txt"
            fi
            echo false
        }
        . ./backup.sh
    """
    result = subprocess.run(
        [shell, "-c", wrapper, "./backup.sh", "--container", "sample", "--no-stop", "--keep", "1"],
        cwd=tmp_path, env={**os.environ, "NEKO_BACKUP_LOCK_DIR": "./locks", "LAYOUT": layout, "AREA": area},
        capture_output=True, encoding="utf-8", timeout=30,
    )
    archives = list(out.glob("*.tar.gz"))
    assert retained.read_bytes() == b"save separately"
    if handoff:
        assert result.returncode != 0 and "迁移事务" in result.stderr
        assert ("将打包:" in result.stdout) == (layout == "handoff_late")
        assert archives == [old] and old.read_bytes() == before
        assert work.read_bytes() == b"original work"
        return
    if pending:
        assert (held / "hobbies").is_dir()
        if published:
            assert work.read_bytes() == b"active work"
        else:
            assert not work.parent.exists()
        if not empty:
            assert (held / "hobbies" / work.name).read_bytes() == b"original work"
        assert result.returncode != 0 and "companion/hobbies" in result.stderr
        assert "迁移事务" in result.stderr and "联系维护者" in result.stderr
        assert ("将打包:" in result.stdout) == (layout == "late")
        assert archives == [old] and old.read_bytes() == before
        return
    assert "companion/hobbies.neko-kept-*" in result.stdout
    if layout in ("removed", "replaced"):
        assert (work.parent.parent / "parked" / work.name).read_bytes() == b"original work"
        if layout == "replaced":
            assert work.read_bytes().strip() == b"replacement"
        assert result.returncode != 0 and "companion/hobbies" in result.stderr
        assert archives == [old] and old.read_bytes() == before
    else:
        assert result.returncode == 0, result.stderr
        assert len(archives) == 1
        with tarfile.open(archives[0]) as archive:
            assert config.relative_to(home).as_posix() in archive.getnames()
            assert retained.relative_to(home).as_posix() not in archive.getnames()
            assert not any(".smtx" in name for name in archive.getnames())
            if layout == "present":
                drawing = archive.extractfile(work.relative_to(home).as_posix())
                assert drawing and drawing.read() == b"original work"


def test_entrypoint_ssl_preserves_existing_certs_by_default():
    """Entrypoint must default AUTO_REGENERATE_CERT to 0 and never rm -f SSL files."""
    entrypoint = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "AUTO_REGENERATE_CERT:-0" in entrypoint
    assert "AUTO_REGENERATE_CERT:-1" not in entrypoint
    assert 'rm -f "$cert_file"' not in entrypoint
    assert 'rm -f "$key_file"' not in entrypoint
    assert 'ssl_cert="/home/neko/ssl/N.E.K.O.crt"' not in entrypoint
    assert 'ssl_key="/home/neko/ssl/N.E.K.O.key"' not in entrypoint
    assert 'local ssl_dir="${NEKO_SSL_DIR:-/home/neko/ssl}"' in entrypoint

    import shutil
    import subprocess

    bash_bin = shutil.which("bash")
    openssl_bin = shutil.which("openssl")
    if not bash_bin or not openssl_bin:
        return
    res = subprocess.run(
        [bash_bin, str(ROOT / "docker" / "test-entrypoint-ssl.sh")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"test-entrypoint-ssl.sh failed:\n{res.stdout}\n{res.stderr}"


def test_telemetry_compose_uses_named_volume():
    """Telemetry compose must use a named volume instead of host ./data bind mount."""
    compose = yaml.safe_load(
        (ROOT / "local_server" / "telemetry_server" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    service = compose["services"]["telemetry"]
    volumes = service["volumes"]
    assert any(isinstance(v, str) and v.startswith("telemetry-data:/app/data") for v in volumes)
    assert not any("./data:/app/data" in str(v) for v in volumes)
    assert "telemetry-data" in (compose.get("volumes") or {})


def test_dockerignore_does_not_hide_the_docs_the_runtime_reads():
    """docs/ must stay in the build context as a whole.

    main_routers/voice_identity_router.py reads
    docs/development/voice-readiness.md at runtime. When it is missing there is
    no error -- the guide silently falls back to its built-in stub text.

    This asserts "docs is not excluded", not "excluded then re-included with !".
    Re-inclusion depends on whether Docker's context walker descends into an
    already-excluded directory, and the exception pattern must be a literal
    prefix of that directory to work at all. docs/ is ~9 MB (about 0.6% of the
    image), which is not worth trading for a failure mode with no symptoms.
    """
    patterns = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for pattern in patterns:
        assert pattern not in {"docs", "docs/", "docs/**"}, (
            f".dockerignore 排除了 {pattern}：运行时要读的指南与 readiness 文档"
            "会静默变成内置短桩"
        )


def _dockerignore_excludes(rel_path: str, patterns: list[str]) -> bool:
    """Evaluate Docker .dockerignore inclusion/exclusion rules for a relative path."""
    import fnmatch
    from pathlib import PurePosixPath

    excluded = False
    path_obj = PurePosixPath(rel_path)
    for raw in patterns:
        negated = raw.startswith("!")
        pat = raw[1:] if negated else raw
        pat = pat.strip().lstrip("/")
        if not pat:
            continue
        matched = False
        if "**" in pat:
            # Support leading "**/" recursive patterns in .dockerignore.
            sub_pat = pat.replace("**/", "")
            matched = (
                fnmatch.fnmatch(rel_path, pat)
                or fnmatch.fnmatch(path_obj.name, sub_pat)
                or any(fnmatch.fnmatch(str(p), pat) for p in [path_obj, *path_obj.parents] if str(p) != ".")
            )
        else:
            matched = fnmatch.fnmatch(rel_path, pat)
        if matched:
            excluded = not negated
    return excluded


def test_dockerignore_excludes_dotenv_secrets_and_keeps_env_template():
    """Root and nested .env files must stay out of the Docker build context while docker/env.template remains."""
    patterns = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for required in (".env", ".env.*", "*.env", "**/.env", "**/.env.*", "**/*.env"):
        assert required in patterns, f".dockerignore is missing secret exclusion pattern: {required}"

    for secret_path in (
        ".env",
        ".env.local",
        "prod.env",
        "docker/.env",
        "docker/.env.prod",
        "docker/secrets.env",
    ):
        assert _dockerignore_excludes(secret_path, patterns), f"Expected .dockerignore to exclude {secret_path}"

    assert not _dockerignore_excludes("docker/env.template", patterns), (
        "docker/env.template must stay in the Docker build context"
    )


def test_workspace_context_excludes_host_dependencies_secrets_and_stale_outputs():
    patterns = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for path in (
        "node_modules", "frontend/plugin-manager/node_modules", "frontend/shared/nested/node_modules",
        ".npmrc", "frontend/app-shell/.npmrc", "frontend/plugin-manager/.npmrc",
        "frontend/react-neko-chat/tsconfig.app.tsbuildinfo", "frontend/plugin-manager/dist",
        "static/react/neko-chat", "static/dist/app-shell",
    ):
        assert _dockerignore_excludes(path, patterns), f"Host entry could leak into the image: {path}"

    for path in (
        "package.json", "package-lock.json", "frontend/app-shell/package.json",
        "frontend/react-neko-chat/package.json", "frontend/plugin-manager/package.json",
        "frontend/shared-yui-guide/package.json", "frontend/shared-contracts/package.json",
        "static/avatar/avatar-ui-icons.js", "static/plugin-ui-sdk/display.js",
    ):
        for entry in (Path(path), *Path(path).parents):
            assert not _dockerignore_excludes(entry.as_posix(), patterns), f"Build input excluded: {path}"


def test_entrypoint_exports_shared_instance_id_before_starting_services():
    """Ensure Docker three-process launches share one NEKO_INSTANCE_ID for internal CSRF tokens (#4019 P4/R04)."""
    entrypoint_path = ROOT / "docker" / "entrypoint.sh"
    script = entrypoint_path.read_text(encoding="utf-8")

    assert "ensure_shared_instance_id" in script
    assert "tr -d '-" not in script, "tr -d option argument must not begin with a hyphen"
    start_block = script.split("start_services()", 1)[1].split("\n}\n", 1)[0]
    ensure_pos = start_block.index("ensure_shared_instance_id")
    for launch_marker in ("app.memory_server", "app.main_server", "app.agent_server"):
        launch_pos = start_block.index(launch_marker)
        assert ensure_pos < launch_pos, (
            f"entrypoint must export NEKO_INSTANCE_ID before launching {launch_marker}"
        )

    # Never echo or log the shared instance ID value (it seeds AUTOSTART_CSRF_TOKEN).
    for line in script.splitlines():
        if "echo" in line:
            assert "$NEKO_INSTANCE_ID" not in line and "${NEKO_INSTANCE_ID" not in line, (
                f"entrypoint must not expand NEKO_INSTANCE_ID in logs: {line}"
            )

    bash_bin = shutil.which("bash")
    if not bash_bin:
        return

    # Extract only ensure_shared_instance_id and run it in a clean env without BASH_ENV.
    fn_start = script.index("ensure_shared_instance_id()")
    fn_end = script.index("\n}\n", fn_start) + 3
    fn_src = script[fn_start:fn_end]

    import os
    import sys

    probe_env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}

    probe_generated = subprocess.run(
        [
            bash_bin,
            "-euo",
            "pipefail",
            "-c",
            f'{fn_src}\nunset NEKO_INSTANCE_ID\nensure_shared_instance_id "$1"\n'
            '"$1" -c "import os; print(os.environ[\'NEKO_INSTANCE_ID\'])"',
            "bash",
            sys.executable,
        ],
        env=probe_env,
        capture_output=True,
        text=True,
        check=True,
    )
    generated_lines = probe_generated.stdout.strip().splitlines()
    assert len(generated_lines) == 1
    assert re.fullmatch(r"[0-9a-f]{32}", generated_lines[0]), generated_lines

    probe_preserved = subprocess.run(
        [
            bash_bin,
            "-euo",
            "pipefail",
            "-c",
            f'{fn_src}\nexport NEKO_INSTANCE_ID="custom-shared-id"\n'
            'ensure_shared_instance_id "$1"\n'
            '"$1" -c "import os; print(os.environ[\'NEKO_INSTANCE_ID\'])"',
            "bash",
            sys.executable,
        ],
        env=probe_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe_preserved.stdout.strip() == "custom-shared-id"


def test_entrypoint_hands_the_tool_registration_credential_to_main_and_agent_only():
    """Docker three-process launches give main_server and agent_server one shared
    tool registration credential through read-once files, never through the
    environment or the log."""
    script = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    start_block = script.split("start_services()", 1)[1].split("\n}\n", 1)[0]
    prepare_pos = start_block.index("prepare_tool_registration_token_files")
    for launch_marker in ("app.main_server", "app.agent_server"):
        assert prepare_pos < start_block.index(launch_marker)
    lines = start_block.splitlines()

    def launch_command(module: str) -> str:
        # The runuser line and its continuation line form one command.
        index = next(i for i, line in enumerate(lines) if f"-m {module}" in line)
        return lines[index - 1] + lines[index] if lines[index - 1].rstrip().endswith("\\") else lines[index]

    assert "NEKO_TOOL_REGISTRATION_TOKEN_FILE=\"$TOOL_REGISTRATION_TOKEN_DIR/main\"" in launch_command("app.main_server")
    assert "NEKO_TOOL_REGISTRATION_TOKEN_FILE=\"$TOOL_REGISTRATION_TOKEN_DIR/agent\"" in launch_command("app.agent_server")
    assert "NEKO_TOOL_REGISTRATION_TOKEN" not in launch_command("app.memory_server")
    # Each server's credential file must be consumed before the start goes on;
    # one never consumed fails the start, and neither file is left behind.
    helper_start = script.index("wait_for_tool_registration_credential()")
    helper = script[helper_start:script.index("\n}\n", helper_start)]
    assert 'kill -0 "$pid"' in helper
    failure = helper.split('if [ -e "$file" ]; then', 1)[1]
    assert 'rm -rf "$TOOL_REGISTRATION_TOKEN_DIR"' in failure
    assert "return 1" in failure
    assert 'wait_for_tool_registration_credential main "$pid" || return 1' in start_block
    assert 'wait_for_tool_registration_credential agent "$pid" || return 1' in start_block
    # Nothing of the credential stays on disk once the servers are started.
    assert start_block.index('rm -rf "$TOOL_REGISTRATION_TOKEN_DIR"') < start_block.index("Performing health checks")
    services = re.search(r"local services=\(([^)]*)\)", start_block).group(1)
    assert services.index("app/main_server/") < services.index("app/agent_server/")
    assert "export NEKO_TOOL_REGISTRATION_TOKEN" not in script
    for line in script.splitlines():
        if "echo" in line:
            assert "$token" not in line and "${token" not in line, line

    bash_bin = shutil.which("bash")
    if not bash_bin:
        return
    fn_start = script.index("prepare_tool_registration_token_files()")
    fn_end = script.index("\n}\n", fn_start) + 3
    fn_src = script[fn_start:fn_end]

    import os
    import sys

    probe_env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    probe = subprocess.run(
        [
            bash_bin, "-euo", "pipefail", "-c",
            f'{fn_src}\nprepare_tool_registration_token_files "$1"\n'
            # Git Bash on Windows: hand Python a native path.
            '{ cygpath -w "$TOOL_REGISTRATION_TOKEN_DIR" 2>/dev/null || printf "%s\\n" "$TOOL_REGISTRATION_TOKEN_DIR"; }',
            "bash", sys.executable,
        ],
        env=probe_env, capture_output=True, text=True, check=True,
    )
    token_dir = Path(probe.stdout.strip().splitlines()[-1])
    try:
        # Python's stat, not GNU stat flags, so the probe also runs on macOS.
        # POSIX modes only: NTFS does not keep them.
        if os.name == "posix":
            assert stat.S_IMODE(os.stat(token_dir).st_mode) == 0o700
            for name in ("main", "agent"):
                assert stat.S_IMODE(os.stat(token_dir / name).st_mode) == 0o600
        main_value = (token_dir / "main").read_text(encoding="utf-8")
        agent_value = (token_dir / "agent").read_text(encoding="utf-8")
        assert main_value and main_value == agent_value
    finally:
        shutil.rmtree(token_dir, ignore_errors=True)


def test_entrypoint_recovers_character_operations_before_the_memory_server_starts():
    """The container skips the launcher, so it runs the launcher's recovery of an
    interrupted character rename / delete itself: in the foreground, as the
    servers' user, before the memory server opens any character's database, and
    without letting a failure stop the start."""
    script = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    start_block = script.split("start_services()", 1)[1].split("\n}\n", 1)[0]
    lines = start_block.splitlines()
    index = next(i for i, line in enumerate(lines) if "-m launcher_core.character_operation_recovery" in line)
    command = lines[index]
    continuation = lines[index + 1] if command.rstrip().endswith("\\") else ""

    assert command.strip().startswith('runuser -u neko -- "$VENV_PYTHON" -m launcher_core.character_operation_recovery')
    assert "&" not in command.replace("&&", "") and "&" not in continuation.replace("&&", "")
    assert continuation.strip().startswith("|| "), "a failed recovery must not stop the start"
    recovery_pos = start_block.index("-m launcher_core.character_operation_recovery")
    for launch_marker in ("-m app.memory_server", "-m app.main_server", "-m app.agent_server"):
        assert recovery_pos < start_block.index(launch_marker)
    assert (ROOT / "launcher_core" / "character_operation_recovery.py").is_file()


def test_credential_wait_fails_when_the_server_exits_without_reading_its_file(tmp_path):
    bash_bin = shutil.which("bash")
    if not bash_bin or os.name != "posix":
        pytest.skip("needs a POSIX bash")
    script = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    start = script.index("wait_for_tool_registration_credential()")
    fn_src = script[start:script.index("\n}\n", start) + 3]
    token_dir = tmp_path / "tokens"
    token_dir.mkdir()
    for name in ("main", "agent"):
        (token_dir / name).write_text("value", encoding="utf-8")

    def run(body: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [bash_bin, "-uo", "pipefail", "-c", f'{fn_src}\nTOOL_REGISTRATION_TOKEN_DIR="$1"\n{body}', "bash", str(token_dir)],
            capture_output=True, text=True, timeout=30,
        )

    # The server reads its file: the wait returns success.
    consumed = run('( sleep 0.3; rm -f "$TOOL_REGISTRATION_TOKEN_DIR/agent" ) & reader=$!\n'
                   'wait_for_tool_registration_credential agent "$reader"; echo "rc=$?"')
    assert "rc=0" in consumed.stdout
    assert (token_dir / "main").exists()

    # The server exits without reading it: failure, and the directory is removed.
    exited = run('true & gone=$!; wait "$gone"\n'
                 'wait_for_tool_registration_credential main "$gone"; echo "rc=$?"')
    assert "rc=1" in exited.stdout
    assert not token_dir.exists()


def test_backup_covers_plugin_host_state_and_slim_excludes_vendor_layouts():
    """backup.sh must back up plugin_host_state.json (and scoped variants) and exclude all vendor layouts under --slim."""
    script = (ROOT / "docker" / "backup.sh").read_text(encoding="utf-8")
    block = script.split('MUST_LIST="', 1)[1].split('"', 1)[0]
    listed = {line.strip() for line in block.splitlines() if line.strip()}

    assert "plugin_host_state.json" in listed
    assert "plugins.lock.json" in listed
    assert script.count('"$state"/plugin_host_state.*.json') >= 2
    assert script.count('"$state"/plugins.*.lock.json') >= 2

    for exclude in (
        "--exclude=*/.neko-plugin-installations/plugins/.v",
        "--exclude=*/.neko-plugin-installations/plugins/*/vendor",
        "--exclude=*/.neko-plugin-installations/plugins/.g/*/*/vendor",
    ):
        assert exclude in script, f"docker/backup.sh --slim missing {exclude}"


def test_entrypoint_warns_when_plugin_host_state_or_install_lock_is_outside_mount():
    """warn_plugin_roots_outside_mount must inspect NEKO_PLUGIN_HOST_STATE_PATH and NEKO_PLUGIN_INSTALL_LOCK_PATH (not regenerable NEKO_BLOB_STORE_DIR)."""
    script = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    fn_start = script.index("warn_plugin_roots_outside_mount()")
    fn_body = script[fn_start:script.index("\n}\n", fn_start)]

    for var in (
        "PLUGIN_CONFIG_ROOT",
        "PLUGIN_PACKAGES_ROOT",
        "PACKAGE_PROFILES_ROOT",
        "NEKO_PLUGIN_HOST_STATE_PATH",
        "NEKO_PLUGIN_INSTALL_LOCK_PATH",
    ):
        assert var in fn_body, f"warn_plugin_roots_outside_mount missing {var}"
    assert "NEKO_BLOB_STORE_DIR" not in fn_body
