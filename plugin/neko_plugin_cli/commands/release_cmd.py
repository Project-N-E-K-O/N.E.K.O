"""Repository health and release readiness commands."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from packaging.version import InvalidVersion, Version

from .. import core
from ..core.plugin_source import load_plugin_source
from ..paths import CliDefaults
from ..plugin_import_alias import PLUGIN_ID_ENV, PLUGIN_SOURCE_ENV
from ..repo_state import committed_file_sizes, git_output, ignored_untracked_paths, worktree_dirty_paths
from ..templates import agent_kit
from ._resolve import parse_github_repository_remote, resolve_plugin_dir_candidate
from .validate_cmd import (
    SYMLINK_ERROR,
    collect_advisory_issues,
    collect_runtime_advisory_issues,
    validate_plugin_dir,
)


Issue = tuple[str, str]
_MARKET_REPO_PREFIX = "n.e.k.o_plugin_"
_MARKET_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_DIRTY_PATHS_SHOWN = 5
_WORKTREE_NOT_COMMITTED = "git working tree has uncommitted or untracked files"
_AGENT_KIT_OUTDATED = "agent kit snapshot is older than this neko-plugin CLI"
# Market limits (N.E.K.O-PluginMarket app/core/plugin_identity.py, app/core/plugin_version.py).
_MARKET_MAX_PLUGIN_ID_CHARS = 100
_MARKET_MAX_VERSION_CHARS = 50
# Limits of the Market's security scan of the source archive GitHub builds for
# the release commit (N.E.K.O-PluginMarket app/services/plugin_security.py).
_MARKET_MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
_MARKET_MAX_FILE_BYTES = 2 * 1024 * 1024
_MARKET_MAX_ARCHIVE_ENTRIES = 5000
# The release package is also scanned, unpacked in memory.
_MARKET_MAX_EXPANDED_BYTES = 128 * 1024 * 1024
# File starts the scan treats as a binary whatever the file is called.
_MARKET_BINARY_SIGNATURES = (
    b"MZ", b"\x7fELF", b"PK\x03\x04", b"PK\x05\x06", b"\x1f\x8b",
    b"7z\xbc\xaf\x27\x1c", b"Rar!", b"\x28\xb5\x2f\xfd", b"\x00asm", b"BZh", b"\xfd7zXZ\x00",
    b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
)
_MARKET_BINARY_SUFFIXES = frozenset(
    {
        ".exe", ".dll", ".pyd", ".so", ".dylib", ".wasm", ".zip", ".whl", ".pyc",
        ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".neko-plugin", ".neko-bundle",
    }
)
# The scan streams media and model files instead of reading them, so the
# per-file limit does not apply to them.
_MARKET_ASSET_SUFFIXES = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp3", ".mp4", ".wav",
        ".woff", ".woff2", ".ttf", ".onnx", ".pt", ".safetensors", ".gguf",
    }
)


def _tri(english: str, chinese: str, japanese: str) -> str:
    return f"{english} / {chinese} / {japanese}"


def _validate_source(plugin_dir: Path, defaults: CliDefaults, *, strict: bool, release: bool) -> list[Issue]:
    ignored_paths = _link_scan_ignored_paths(plugin_dir, defaults)
    issues = validate_plugin_dir(
        plugin_dir,
        strict=strict,
        release=release,
        require_matching_directory_name=_is_builtin_source_plugin_dir(plugin_dir, defaults),
        ignored_paths=ignored_paths or (),
    )
    if ignored_paths is None and any(message.startswith(SYMLINK_ERROR) for _, message in issues):
        issues.append(
            ("warning", "could not read gitignored paths from git, so links inside them are reported as errors")
        )
    return issues


def handle_check(args: argparse.Namespace) -> int:
    command_label = getattr(args, "_command_label", "check")
    try:
        defaults = args._defaults.with_plugins_root(getattr(args, "plugins_root", None))
        plugin_dir = resolve_plugin_dir_candidate(args.plugin, defaults=defaults)
        source = load_plugin_source(plugin_dir)
        issues = _validate_source(plugin_dir, defaults, strict=args.strict, release=False)
        issues.extend(_diagnose_repository(plugin_dir, defaults=defaults))
        issues.extend(_diagnose_agent_kit(plugin_dir))
        # Advisory only: printed, never counted toward the exit code. Release
        # checks (and thus precheck and Market CI) do not run them.
        issues.extend(collect_advisory_issues(plugin_dir))
        issues.extend(collect_runtime_advisory_issues(plugin_dir))
    except Exception as exc:
        print(f"[FAIL] {command_label}: {exc}", file=sys.stderr)
        return 1

    errors = [issue for issue in issues if issue[0] == "error"]
    warnings = [issue for issue in issues if issue[0] == "warning"]

    status = "[FAIL]" if errors else "[OK]"
    stream = sys.stderr if errors else sys.stdout
    print(f"{status} {source.plugin_id}: {command_label} found {len(errors)} error(s), {len(warnings)} warning(s)", file=stream)
    print(f"  path={plugin_dir}")
    print(f"  version={source.version}")
    print(f"  entry={source.entry_point}")
    _print_issues(issues, plugin_id=source.plugin_id, plugin_dir=plugin_dir, show_fixes=True)
    return 1 if errors else 0


def _market_security_checks_enabled() -> bool:
    # Market currently defaults to its pre-#191 review flow (344406f0).
    # Keep the paused scanner available without blocking ordinary releases.
    return os.environ.get("NEKO_PLUGIN_MARKET_SECURITY_CHECKS") == "1"


def handle_release_check(args: argparse.Namespace) -> int:
    command_label = getattr(args, "_command_label", "check --release")
    try:
        defaults = args._defaults.with_plugins_root(getattr(args, "plugins_root", None))
        plugin_dir = resolve_plugin_dir_candidate(args.plugin, defaults=defaults)
        source = load_plugin_source(plugin_dir)
        issues = _validate_source(plugin_dir, defaults, strict=True, release=True)
        # Both Market workflows reject such an ID before anything else runs.
        issues.extend(_diagnose_market_plugin_id(source.plugin_id))
        market_release = getattr(args, "market_release", False)
        # CI builds the pushed commit, not the working tree.
        issues.extend(_diagnose_repository(plugin_dir, defaults=defaults, release=True, own_checkout=market_release))
        market_security_checks = _market_security_checks_enabled()
        source_scanned = False
        if market_release:
            repository_root = _repository_root(plugin_dir, defaults, own_checkout=True)
            issues.extend(
                _diagnose_market_release(
                    plugin_dir,
                    repository_root=repository_root,
                    plugin_id=source.plugin_id,
                    version=source.version,
                    github_repository=getattr(args, "_release_repository", None),
                    ref_name=getattr(args, "_release_ref_name", None),
                )
            )
            if market_security_checks and repository_root is not None:
                source_issues = _diagnose_market_source_archive(repository_root)
                if source_issues is None:
                    issues.append(("warning", "git ls-tree failed; Market source archive limits were not checked"))
                else:
                    issues.extend(source_issues)
                    source_scanned = True
        errors = [issue for issue in issues if issue[0] == "error"]
        if errors:
            print(f"[FAIL] {source.plugin_id}: {command_label} blocked by validation errors", file=sys.stderr)
            _print_issues(issues, plugin_id=source.plugin_id, plugin_dir=plugin_dir, show_fixes=True)
            return 1

        test_result = _run_tests(
            plugin_dir,
            plugin_id=source.plugin_id,
            defaults=defaults,
            skip_tests=args.skip_tests,
        )
        target_dir = Path(args.target_dir).expanduser().resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        package_path = target_dir / f"{source.plugin_id}.neko-plugin"
        build_result = core.build_plugin(plugin_dir, package_path)
        for warning in build_result.warnings:
            print(f"[WARN] {warning}", file=sys.stderr)
        inspect_result = core.inspect_package(build_result.package_path)
        if inspect_result.payload_hash_verified is not True:
            print("[FAIL] package payload hash verification failed", file=sys.stderr)
            return 1
        market_check_mode = "legacy"
        if market_security_checks:
            package_issues = _diagnose_market_package(build_result.package_path)
            if package_issues:
                print(f"[FAIL] {source.plugin_id}: {command_label} built a package the Market rejects", file=sys.stderr)
                _print_issues(package_issues)
                return 1
            market_check_mode = "source-security" if source_scanned else "package-security"
    except Exception as exc:
        print(f"[FAIL] {command_label}: {exc}", file=sys.stderr)
        return 1

    print(f"[OK] {source.plugin_id}: {command_label} passed")
    print(f"  market_check_mode={market_check_mode}")
    print(f"  version={source.version}")
    print(f"  package={build_result.package_path}")
    print(f"  package_sha256={_sha256_file(build_result.package_path)}")
    print(f"  payload_hash={inspect_result.payload_hash}")
    print(f"  payload_hash_verified={inspect_result.payload_hash_verified}")
    print(f"  tests={test_result}")
    for severity, message in issues:
        if severity in ("warning", "info"):
            print(f"  [{severity.upper()}] {message}")
    return 0


def _is_builtin_source_plugin_dir(plugin_dir: Path, defaults: CliDefaults) -> bool:
    built_in_plugins_root = (defaults.plugin_root / "plugins").resolve()
    return (
        defaults.plugins_root.resolve() == built_in_plugins_root
        and plugin_dir.parent.resolve() == built_in_plugins_root
    )


def _repository_root(plugin_dir: Path, defaults: CliDefaults, *, own_checkout: bool = False) -> Path | None:
    """The git repository that holds the plugin source, or None.

    Plugins in this CLI checkout's built-in root count as CI mounts, even when
    the copied source carries a .git directory, unless ``own_checkout`` is set:
    ``--market-release`` is for the author, whose own repository the tutorial
    puts there. Other repositories may use the same plugin/plugins layout and
    must still be diagnosed normally.
    """
    if _is_builtin_source_plugin_dir(plugin_dir, defaults):
        return _own_checkout(plugin_dir) if own_checkout else None
    toplevel = git_output(plugin_dir, "rev-parse", "--show-toplevel")
    if not toplevel:
        return None
    root = Path(toplevel).resolve()
    return None if root == defaults.repo_root.resolve() else root


def _own_checkout(plugin_dir: Path) -> Path | None:
    """The plugin directory when it is a git checkout of its own, as init leaves it."""
    toplevel = git_output(plugin_dir, "rev-parse", "--show-toplevel")
    return plugin_dir if toplevel and Path(toplevel).resolve() == plugin_dir.resolve() else None


def _link_scan_ignored_paths(plugin_dir: Path, defaults: CliDefaults) -> list[str] | None:
    """Read ignored paths only from a plugin checkout, never the host repository."""
    if _is_builtin_source_plugin_dir(plugin_dir, defaults):
        # A nested checkout can identify local dependencies even though the
        # built-in root skips repository readiness checks for CI mounts.
        if _own_checkout(plugin_dir) is None:
            return []
    elif _repository_root(plugin_dir, defaults) is None:
        return []
    return ignored_untracked_paths(plugin_dir)


def _diagnose_repository(
    plugin_dir: Path, *, defaults: CliDefaults, release: bool = False, own_checkout: bool = False,
) -> list[Issue]:
    """Local git readiness; with ``release`` an uncommitted tree is an error.
    ``own_checkout``: see :func:`_repository_root`."""
    # Checked before git itself: nothing here needs git, so do not ask for it.
    if _is_builtin_source_plugin_dir(plugin_dir, defaults) and not (own_checkout and _own_checkout(plugin_dir)):
        # _repository_root skips this root (CI mounts, first-party plugins)
        # even when the plugin carries its own .git (as init leaves it), so
        # say what is skipped instead of claiming there is no repository.
        return [
            (
                "warning",
                _tri(
                    "git checks are skipped for plugins in the built-in plugins root (plugin/plugins)",
                    "内置插件目录（plugin/plugins）下的插件不做 Git 检查",
                    "組み込みプラグインディレクトリ（plugin/plugins）配下のプラグインでは Git チェックを省略します",
                ),
            )
        ]
    if shutil.which("git") is None:
        return [("warning", "git executable not found")]
    repository_root = _repository_root(plugin_dir, defaults, own_checkout=own_checkout)
    if repository_root is None:
        return [("warning", "plugin source directory does not have its own git repository")]

    issues: list[Issue] = []
    # check --market-release reports a missing origin as an error itself.
    if not release and not git_output(repository_root, "remote", "get-url", "origin"):
        issues.append(("warning", "git remote 'origin' is not configured"))

    dirty = worktree_dirty_paths(plugin_dir)
    if dirty is None:
        issues.append(("warning", "git status failed"))
    elif dirty:
        shown = _shown_paths(dirty)
        issues.append(
            (
                "error" if release else "warning",
                _tri(
                    f"{_WORKTREE_NOT_COMMITTED}: {shown}",
                    f"Git 工作区有未提交或未跟踪的文件：{shown}",
                    f"Git 作業ツリーに未コミットまたは未追跡のファイルがあります: {shown}",
                ),
            )
        )
    return issues


def _diagnose_agent_kit(plugin_dir: Path) -> list[Issue]:
    """A warning only: a stale or unstamped skill snapshot never fails check."""
    relative = agent_kit.SKILL_TARGET_DIR / agent_kit.SKILL_ENTRY_NAME
    entry = plugin_dir / relative
    try:
        # A linked snapshot (e.g. a shared skill folder) is the user's to
        # update: setup-repo never writes through links, so stay silent.
        has_snapshot = entry.is_file() and not agent_kit.passes_through_symlink(plugin_dir, relative)
    except OSError:
        # Cannot even look (e.g. permissions): an advisory check stays silent.
        has_snapshot = False
    if not has_snapshot:
        # No snapshot (agent kit not generated or removed): nothing to refresh.
        return []
    try:
        stamp = agent_kit.snapshot_cli_version(entry.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        # Unreadable: as when it cannot be inspected, an advisory check
        # stays silent rather than suggest rewriting a file it cannot read.
        return []
    current = agent_kit.CLI_VERSION
    if stamp is not None:
        try:
            if Version(stamp) >= Version(current):
                return []
        except InvalidVersion:
            # An unparseable stamp cannot prove the snapshot is current, so
            # fall through to the warning like a missing one.
            pass
    generated_by = stamp or "?"
    return [
        (
            "warning",
            _tri(
                f"{_AGENT_KIT_OUTDATED}: {agent_kit.SKILL_TARGET_DIR.as_posix()} "
                f"was generated by {generated_by}, this CLI is {current}",
                f"agent kit 快照早于当前 neko-plugin CLI：{agent_kit.SKILL_TARGET_DIR.as_posix()} "
                f"由 {generated_by} 生成，当前 CLI 为 {current}",
                f"agent kit のスナップショットが現在の neko-plugin CLI より古いです："
                f"{agent_kit.SKILL_TARGET_DIR.as_posix()} は {generated_by} で生成され、現在の CLI は {current} です",
            ),
        )
    ]


def _diagnose_market_plugin_id(plugin_id: str) -> list[Issue]:
    if len(plugin_id) > _MARKET_MAX_PLUGIN_ID_CHARS:
        return [
            (
                "error",
                _tri(
                    f"Market plugin ID must be at most {_MARKET_MAX_PLUGIN_ID_CHARS} characters, got {len(plugin_id)}",
                    f"Market 插件 ID 最多 {_MARKET_MAX_PLUGIN_ID_CHARS} 个字符，当前为 {len(plugin_id)} 个",
                    f"Market プラグイン ID は {_MARKET_MAX_PLUGIN_ID_CHARS} 文字以内である必要があります。現在: {len(plugin_id)} 文字",
                ),
            )
        ]
    if _MARKET_PLUGIN_ID_RE.fullmatch(plugin_id) is not None:
        return []
    return [
        (
            "error",
            _tri(
                f"Market plugin ID must match ^[a-z][a-z0-9_]*$, got {plugin_id}",
                f"Market 插件 ID 必须符合 ^[a-z][a-z0-9_]*$，当前为 {plugin_id}",
                f"Market プラグイン ID は ^[a-z][a-z0-9_]*$ に一致する必要があります。現在値: {plugin_id}",
            ),
        )
    ]


def _diagnose_market_release(
    plugin_dir: Path,
    *,
    repository_root: Path | None,
    plugin_id: str,
    version: str,
    github_repository: str | None = None,
    ref_name: str | None = None,
) -> list[Issue]:
    issues: list[Issue] = []
    expected_repo = f"{_MARKET_REPO_PREFIX}{plugin_id}"
    if github_repository is None:
        github_repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    remote_url = ""
    if repository_root is not None:
        remote_url = git_output(repository_root, "remote", "get-url", "origin") or ""
    repo_name: str | None = None
    if github_repository:
        parts = github_repository.split("/")
        if len(parts) == 2 and all(parts):
            repo_name = parts[1]
        else:
            issues.append(
                (
                    "error",
                    _tri(
                        "GITHUB_REPOSITORY must look like owner/repo",
                        "GITHUB_REPOSITORY 必须采用 owner/repo 格式",
                        "GITHUB_REPOSITORY は owner/repo 形式である必要があります",
                    ),
                )
            )
    elif remote_url:
        repository = parse_github_repository_remote(remote_url)
        if repository is None:
            issues.append(
                (
                    "error",
                    _tri(
                        "git remote 'origin' must point to GitHub for market release",
                        "Market 发布要求 Git remote 'origin' 指向 GitHub",
                        "Market 公開では Git remote 'origin' が GitHub を指す必要があります",
                    ),
                )
            )
        else:
            repo_name = repository.rsplit("/", 1)[-1]
    else:
        issues.append(
            (
                "error",
                _tri(
                    "git remote 'origin' is not configured for market release",
                    "尚未为 Market 发布配置 Git remote 'origin'",
                    "Market 公開用の Git remote 'origin' が設定されていません",
                ),
            )
        )

    if repo_name is not None and repo_name.casefold() != expected_repo.casefold():
        issues.append(("warning", f"recommended market repository name is {expected_repo}, got {repo_name}"))

    if len(version) > _MARKET_MAX_VERSION_CHARS:
        issues.append(
            (
                "error",
                _tri(
                    f"Market version must be at most {_MARKET_MAX_VERSION_CHARS} characters, got {len(version)}",
                    f"Market 版本号最多 {_MARKET_MAX_VERSION_CHARS} 个字符，当前为 {len(version)} 个",
                    f"Market のバージョンは {_MARKET_MAX_VERSION_CHARS} 文字以内である必要があります。現在: {len(version)} 文字",
                ),
            )
        )

    if ref_name is None:
        ref_name = os.environ.get("GITHUB_REF_NAME", "").strip()
    if ref_name:
        ref_version = ref_name[1:] if ref_name.startswith(("v", "V")) else ref_name
        if ref_version != version:
            issues.append(("error", f"release tag {ref_name} does not match plugin.toml version {version}"))
    else:
        issues.append(("warning", "GITHUB_REF_NAME is missing; tag/version alignment was not checked"))

    # CI reads release.yml at the repository root, also for a plugin in a subdirectory.
    release_workflow = (repository_root or plugin_dir) / ".github" / "workflows" / "release.yml"
    if not release_workflow.is_file():
        issues.append(("error", ".github/workflows/release.yml is missing"))

    return issues


def _diagnose_market_source_archive(repository_root: Path) -> list[Issue] | None:
    """Check the Market source limits, or return None if git cannot list the files."""
    files = committed_file_sizes(repository_root)
    if files is None:
        return None

    issues: list[Issue] = []
    binaries = [path for path, _ in files if PurePosixPath(path).suffix.lower() in _MARKET_BINARY_SUFFIXES]
    if binaries:
        shown = _shown_paths(binaries)
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects binary files in the repository: {shown}",
                    f"Market 拒绝仓库中的二进制文件：{shown}",
                    f"Market はリポジトリ内のバイナリファイルを拒否します: {shown}",
                ),
            )
        )
    oversized = [
        path
        for path, size in files
        if size > _MARKET_MAX_FILE_BYTES
        and PurePosixPath(path).suffix.lower() not in _MARKET_BINARY_SUFFIXES | _MARKET_ASSET_SUFFIXES
    ]
    if oversized:
        shown = _shown_paths(oversized)
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects files over 2 MiB: {shown}",
                    f"Market 拒绝超过 2 MiB 的文件：{shown}",
                    f"Market は 2 MiB を超えるファイルを拒否します: {shown}",
                ),
            )
        )
    # GitHub's source zip holds one entry per file and per directory, under a
    # top-level directory of its own.
    directories = {parent for path, _ in files for parent in PurePosixPath(path).parents}
    entries = len(files) + len(directories)
    if entries > _MARKET_MAX_ARCHIVE_ENTRIES:
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects a source archive with more than {_MARKET_MAX_ARCHIVE_ENTRIES} "
                    f"files and directories, got {entries}",
                    f"Market 拒绝文件和目录总数超过 {_MARKET_MAX_ARCHIVE_ENTRIES} 的源码包，当前为 {entries}",
                    f"Market はファイルとディレクトリが合計 {_MARKET_MAX_ARCHIVE_ENTRIES} を超えるソースアーカイブを拒否します。現在: {entries}",
                ),
            )
        )
    total = sum(size for _, size in files)
    # Git blob sizes are expanded sizes, not the compressed GitHub ZIP size.
    if total > _MARKET_MAX_EXPANDED_BYTES:
        mib = f"{total / (1024 * 1024):.1f} MiB"
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects a expanded source files over 128 MiB; committed files total {mib}",
                    f"Market 拒绝展开后超过 128 MiB 的源码；已提交文件共 {mib}",
                    f"Market は 展開後 128 MiB を超えるソースを拒否します。コミット済みファイルの合計: {mib}",
                ),
            )
        )
    return issues


def _diagnose_market_package(package_path: Path) -> list[Issue]:
    """The Market's scan limits for the built release package.

    Mirrors N.E.K.O-PluginMarket app/services/plugin_security.py ``_scan_archive``
    and the package size check in app/services/release_security.py.
    """
    issues: list[Issue] = []
    size = package_path.stat().st_size
    if size > _MARKET_MAX_ARCHIVE_BYTES:
        mib = f"{size / (1024 * 1024):.1f} MiB"
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects a package over 32 MiB; this package is {mib}",
                    f"Market 拒绝超过 32 MiB 的插件包；当前包为 {mib}",
                    f"Market は 32 MiB を超えるパッケージを拒否します。このパッケージ: {mib}",
                ),
            )
        )
    with zipfile.ZipFile(package_path) as archive:
        entries = archive.infolist()
        files = [entry for entry in entries if not entry.is_dir()]
        binaries: list[str] = []
        oversized: list[str] = []
        for entry in files:
            suffix = PurePosixPath(entry.filename).suffix.lower()
            with archive.open(entry) as member:
                prefix = member.read(512)
            if (
                suffix in _MARKET_BINARY_SUFFIXES
                or prefix.startswith(_MARKET_BINARY_SIGNATURES)
                or prefix[257:262] == b"ustar"
            ):
                binaries.append(entry.filename)
            elif suffix not in _MARKET_ASSET_SUFFIXES and entry.file_size > _MARKET_MAX_FILE_BYTES:
                oversized.append(entry.filename)
        expanded = sum(entry.file_size for entry in files)
    if binaries:
        shown = _shown_paths(binaries)
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects binary files in the package: {shown}",
                    f"Market 拒绝插件包中的二进制文件：{shown}",
                    f"Market はパッケージ内のバイナリファイルを拒否します: {shown}",
                ),
            )
        )
    if oversized:
        shown = _shown_paths(oversized)
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects package files over 2 MiB: {shown}",
                    f"Market 拒绝插件包中超过 2 MiB 的文件：{shown}",
                    f"Market はパッケージ内の 2 MiB を超えるファイルを拒否します: {shown}",
                ),
            )
        )
    if len(entries) > _MARKET_MAX_ARCHIVE_ENTRIES:
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects a package with more than {_MARKET_MAX_ARCHIVE_ENTRIES} entries, got {len(entries)}",
                    f"Market 拒绝条目超过 {_MARKET_MAX_ARCHIVE_ENTRIES} 个的插件包，当前为 {len(entries)}",
                    f"Market はエントリが {_MARKET_MAX_ARCHIVE_ENTRIES} を超えるパッケージを拒否します。現在: {len(entries)}",
                ),
            )
        )
    if expanded > _MARKET_MAX_EXPANDED_BYTES:
        mib = f"{expanded / (1024 * 1024):.1f} MiB"
        issues.append(
            (
                "error",
                _tri(
                    f"the Market rejects a package that unpacks to over 128 MiB; this one unpacks to {mib}",
                    f"Market 拒绝解压后超过 128 MiB 的插件包；当前为 {mib}",
                    f"Market は展開後 128 MiB を超えるパッケージを拒否します。現在: {mib}",
                ),
            )
        )
    return issues


def _shown_paths(paths: list[str]) -> str:
    shown = ", ".join(paths[:_DIRTY_PATHS_SHOWN])
    if len(paths) > _DIRTY_PATHS_SHOWN:
        shown += f" (+{len(paths) - _DIRTY_PATHS_SHOWN})"
    return shown


def _run_tests(plugin_dir: Path, *, plugin_id: str, defaults: CliDefaults, skip_tests: bool) -> str:
    tests_dir = plugin_dir / "tests"
    if skip_tests:
        return "skipped"
    if not tests_dir.is_dir():
        return "not-found"
    command = [sys.executable, "-m", "pytest"]
    pytest_ini = Path(os.environ.get("NEKO_PLUGIN_TEST_CONFIG", defaults.repo_root / "pytest.ini"))
    if pytest_ini.is_file():
        # CI runs the tests from plugin/plugins/<id> of a N.E.K.O checkout, where
        # pytest picks up that checkout's pytest.ini; use the same configuration.
        test_root = plugin_dir if "NEKO_PLUGIN_TEST_CONFIG" in os.environ else defaults.repo_root
        command += ["-c", str(pytest_ini), "--rootdir", str(test_root)]
    if not plugin_dir.is_relative_to(defaults.plugin_root):
        # pytest would collect every directory from the drive root down to the
        # plugin, and one it cannot read fails the run before any test. Not for
        # a plugin in the checkout, which needs the checkout's plugin/conftest.py.
        command += ["--confcutdir", str(plugin_dir)]
        # That conftest keeps tests away from the user's real data and logs. The
        # packaged CLI has no test tree to load it from; its environment points
        # the data root at a directory of its own instead.
        if (defaults.repo_root / "tests" / "real_data_write_guard.py").is_file():
            command += ["-p", "plugin.conftest"]
    # vendor/ and plugin.plugins.<id> as in the plugin process, wherever the
    # plugin is kept.
    command += ["-p", "plugin.neko_plugin_cli.plugin_import_alias"]
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            filter(None, [str(defaults.repo_root), os.environ.get("PYTHONPATH")])
        ),
        PLUGIN_ID_ENV: plugin_id,
        PLUGIN_SOURCE_ENV: str(plugin_dir),
        # Read once, when the usage tracker is imported: a test run reports nothing.
        "NEKO_DO_NOT_TRACK": "1",
    }
    completed = subprocess.run(
        [*command, str(tests_dir)],
        cwd=plugin_dir,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if completed.returncode != 0:
        output = completed.stdout.strip()
        if output:
            print(output, file=sys.stderr)
        raise RuntimeError(f"tests failed with exit code {completed.returncode}")
    return "passed"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _print_issues(
    issues: list[Issue],
    *,
    plugin_id: str = "",
    plugin_dir: Path | None = None,
    show_fixes: bool = False,
) -> None:
    for severity, message in issues:
        stream = sys.stderr if severity == "error" else sys.stdout
        print(f"  [{severity.upper()}] {message}", file=stream)
        if show_fixes:
            fix = _suggest_fix(message, plugin_id=plugin_id, plugin_dir=plugin_dir)
            if fix:
                print(f"    fix: {fix}", file=stream)
                # On its own line, so the fix line stays one command to copy.
                if plugin_dir is not None and _PLUGIN_DIR_PLACEHOLDER in fix:
                    print(f"    plugin directory: {plugin_dir}", file=stream)


_WINDOWS_SHELL = os.name == "nt"
# Expanded inside double quotes by cmd (%VAR%, !VAR! with delayed expansion)
# or PowerShell ($name, ` escapes), or ending the quoted argument in PowerShell,
# which treats typographic double quotes (U+201C, U+201D, U+201E) like ".
_WINDOWS_EXPANDING_CHARS = "%!$`\u201c\u201d\u201e"
# Shown instead of a path no quoting keeps literal; the user fills it in.
_PLUGIN_DIR_PLACEHOLDER = '"<plugin directory>"'
# Likewise for the values of printed git commands; quoted so that pasting one
# unreplaced passes a literal word rather than a < redirection.
_BRANCH_PLACEHOLDER = '"<branch>"'
_REFSPEC_PLACEHOLDER = '"<branch>:<remote-branch>"'
_REMOTE_PLACEHOLDER = '"<repository-url>"'


def _shell_quote(value: str) -> str | None:
    """Quote one argument of a command the user copies into their shell.

    None when no quoting keeps it literal for every Windows shell (see
    _WINDOWS_EXPANDING_CHARS), which could point the command at another
    directory. A trailing backslash counts too: programs parse ``\\"`` at the
    end of ``"C:\\repo\\"`` as a literal quote and receive ``C:\\repo"``. So does
    a control character: cmd ends the command at a line break.
    """
    if not _WINDOWS_SHELL:
        # POSIX shells expand $ and ` inside double quotes.
        return shlex.quote(value)
    if (
        value.endswith("\\")
        or any(char in value for char in _WINDOWS_EXPANDING_CHARS)
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        return None
    return f'"{value}"'


def _plugin_dir_argument(plugin_dir: Path | None, label: str) -> str:
    """The plugin directory as one argument of a suggested command.

    Falls back to ``label`` when the directory is unknown. For setup-repo a
    path also beats the bare id, which resolves only under the plugins root.
    """
    if plugin_dir is None:
        return label
    target = _shell_quote(str(plugin_dir))
    return _PLUGIN_DIR_PLACEHOLDER if target is None else target


# Nothing a supported shell expands or splits: shlex's safe set without %
# and "," (a PowerShell array), and no leading @ (PowerShell splatting) or
# = (zsh expansion).
_SHELL_PLAIN = re.compile(r"[\w+:./-][\w@+=:./-]*")


def _push_refspec(branch: str, remote_branch: str | None = None) -> str:
    """The ``git push`` refspec for exactly these branches.

    Each side is spelled out as refs/heads/<name>. A short name is refused
    when a tag of the same name exists (``src refspec main matches more than
    one``), and a name starting with + would read as "force" at the start of
    a refspec (``git push origin +main`` force-pushes main); no quoting hides
    either from git.
    """
    if remote_branch is None:
        return f"refs/heads/{branch}"
    return f"refs/heads/{branch}:refs/heads/{remote_branch}"


class PushHint(NamedTuple):
    """A printed ``git push`` and, when it shows a placeholder, what to type there."""

    command: str
    placeholder: str
    # The refspec behind the placeholder, None when the command shows the real one.
    fill_in: str | None


def _push_hint(branch: str, remote_branch: str | None = None) -> PushHint:
    """``git push -u origin <branch>``, or a push to ``remote_branch`` on origin.

    The refspec is one quoted argument (``<branch>:<remote_branch>`` when the
    names differ: a bare ``git push`` is refused under push.default=simple).
    The fill-in is the refspec, not the raw branch, so the user types in the
    spelled-out refs/heads/ form too.
    """
    if remote_branch is None or remote_branch == branch:
        refspec, placeholder = _push_refspec(branch), _BRANCH_PLACEHOLDER
    else:
        refspec, placeholder = _push_refspec(branch, remote_branch), _REFSPEC_PLACEHOLDER
    argument = _shell_argument(refspec, placeholder)
    options = "-u " if remote_branch is None else ""
    return PushHint(
        f"git push {options}origin {argument}",
        placeholder,
        refspec if argument == placeholder else None,
    )


def _push_hint_notes(hint: PushHint) -> tuple[str, str, str]:
    """English, Chinese and Japanese sentences naming what fills the placeholder, or blanks.

    Each is a sentence of its own, never written onto the command: the value
    is shown only because no quoting keeps it literal, so a user who copies
    the command together with it would run it in their shell.
    """
    if hint.fill_in is None:
        return ("", "", "")
    name = hint.placeholder.strip('"')
    return (
        f"In that command, {name} stands for: {hint.fill_in}",
        f"命令中的 {name} 代表：{hint.fill_in}",
        f"コマンドの {name} に入る値：{hint.fill_in}",
    )


def _after_command(notes: tuple[str, str, str]) -> tuple[str, str, str]:
    """``notes`` as the sentences that follow a message ending in a command."""
    en, zh, ja = notes
    return (f". {en}" if en else "", f"。{zh}" if zh else "", f"。{ja}" if ja else "")


def _shell_argument(value: str, placeholder: str) -> str:
    """``value`` as one argument of a printed command, or ``placeholder``.

    Plain values (``main``, a GitHub URL) stay bare. The placeholder (already
    quoted) stands in when no Windows quoting keeps ``value`` literal; see
    _shell_quote. A path never holds ``"``, but a branch name may, and inside
    double quotes it would end the quoting in cmd.
    """
    if _SHELL_PLAIN.fullmatch(value):
        return value
    if _WINDOWS_SHELL and '"' in value:
        return placeholder
    quoted = _shell_quote(value)
    if quoted == value:
        # shlex leaves a leading = bare, which zsh expands to a command path;
        # the value holds only shlex-safe characters, so no ' to escape.
        quoted = f"'{value}'"
    return placeholder if quoted is None else quoted


def _placeholder_path(plugin_dir: Path) -> str | None:
    """The path to fill in when _plugin_dir_argument printed the placeholder."""
    return str(plugin_dir) if _shell_quote(str(plugin_dir)) is None else None


def _placeholder_note(plugin_dir: Path | None) -> str:
    """Names the directory after a command that shows the placeholder, else ''."""
    fill_in = _placeholder_path(plugin_dir) if plugin_dir is not None else None
    return f" (plugin directory: {fill_in})" if fill_in else ""


def _suggest_fix(message: str, *, plugin_id: str, plugin_dir: Path | None) -> str:
    label = plugin_id or "<plugin>"
    if message.endswith("is missing"):
        missing = message.removesuffix(" is missing")
        if missing == "pyproject.toml":
            return "add pyproject.toml when this plugin needs standalone metadata or build rules"
        if missing in {
            "README.md",
            "tests/test_smoke.py",
            ".vscode/settings.json",
            ".vscode/tasks.json",
            ".github/workflows/verify.yml",
            ".github/workflows/release.yml",
            ".gitignore",
        }:
            return f"neko-plugin setup-repo {_plugin_dir_argument(plugin_dir, label)} --github-actions"
    if message.startswith("recommended market repository name is "):
        return "the Market accepts any public GitHub repository name; n.e.k.o_plugin_<plugin_id> is the convention"
    if message.startswith("release tag ") and "does not match plugin.toml version" in message:
        return "update plugin.toml [plugin].version or push a matching tag such as v0.1.0"
    if message == "[plugin.sdk] is missing":
        return "add a [plugin.sdk] table to plugin.toml with recommended and supported SDK ranges"
    if message.startswith("plugin.entry should usually start with"):
        return "check plugin.toml [plugin].entry and make sure it points at the plugin entry class"
    if message.startswith("plugin.id ") and "does not match directory name" in message:
        return _tri(
            "rename the directory to match the plugin id",
            "将目录重命名为与插件 ID 相同的名称",
            "ディレクトリ名をプラグイン ID と同じ名前に変更してください",
        )
    if message.startswith(".gitignore should include "):
        pattern = message.removeprefix(".gitignore should include ")
        return f"add {pattern} to .gitignore"
    if message == "plugin source directory does not have its own git repository":
        if plugin_dir is None:
            return "run git init inside the plugin directory"
        # git -C avoids cd (cmd needs /d across drives) and && (missing in
        # Windows PowerShell 5).
        return f"git -C {_plugin_dir_argument(plugin_dir, '')} init"
    if message == "git remote 'origin' is not configured":
        return f"git remote add origin {_REMOTE_PLACEHOLDER}"
    if message.startswith(_WORKTREE_NOT_COMMITTED):
        return _tri(
            "commit these files or add them to .gitignore; CI checks the pushed commit, not the working tree",
            "提交这些文件或将其加入 .gitignore；CI 检查的是已推送的提交，而不是工作区",
            "これらのファイルをコミットするか .gitignore に追加してください。CI は作業ツリーではなくプッシュ済みのコミットを検査します",
        )
    if message.startswith(_AGENT_KIT_OUTDATED):
        # --no-* keeps the other support files.
        refresh = (
            f"neko-plugin setup-repo {_plugin_dir_argument(plugin_dir, label)} --overwrite "
            "--no-readme --no-tests --no-gitignore --no-vscode"
        )
        return _tri(
            f"{refresh} (rewrites AGENTS.md, CLAUDE.md and the snapshot files; "
            "commit your own edits first so you can restore them)",
            f"{refresh}（会重写 AGENTS.md、CLAUDE.md 和快照文件；先提交你自己的修改，以便恢复）",
            f"{refresh}（AGENTS.md、CLAUDE.md とスナップショットのファイルを書き直します。"
            "自分の変更は先にコミットして、元に戻せるようにしてください）",
        )
    if message == "git executable not found":
        return "install git, then rerun neko-plugin check"
    return ""
