"""neko-plugin build — build one or more plugin package artifacts."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from .. import core
from ..paths import CliDefaults
from ._completers import PLUGIN_NAME_COMPLETER
from ._resolve import resolve_plugin_dirs

_MAX_AUTO_BUNDLE_ID_LEN = 120


def register(subparsers: argparse._SubParsersAction, *, defaults: CliDefaults) -> None:
    parser = subparsers.add_parser("build", help="Build one plugin, multiple plugins, or all plugins")
    plugins_arg = parser.add_argument("plugins", nargs="*", help="Plugin directory names under plugin/plugins")
    plugins_arg.complete = PLUGIN_NAME_COMPLETER  # type: ignore[attr-defined]
    parser.add_argument("-a", "--all", action="store_true", help="Build all plugins under plugin/plugins")
    parser.add_argument("-o", "--out", help="Output file path for a single built plugin")
    parser.add_argument("-t", "--target-dir", default=str(defaults.target_dir), help="Output directory for built plugin archives")
    parser.add_argument("--keep-staging", action="store_true", help="Keep staging directories and expose staged file paths in results")
    parser.add_argument("-b", "--bundle", action="store_true", help="Build selected plugins into a single .neko-bundle archive")
    parser.add_argument("--bundle-id", help="Bundle package id")
    parser.add_argument("--package-name", help="Bundle package name")
    parser.add_argument("--package-description", help="Bundle package description")
    parser.add_argument("--version", help="Bundle package version")
    parser.add_argument(
        "--include-vendor",
        action="store_true",
        help=(
            "Also pack vendor/ for plugins that have a uv.lock (by default they are packed "
            "with the lock only, and users' machines install the dependencies from it)"
        ),
    )
    parser.set_defaults(handler=handle, _defaults=defaults)


def handle(args: argparse.Namespace) -> int:
    defaults: CliDefaults = args._defaults

    if args.out and not args.bundle and (args.all or len(args.plugins) != 1):
        print("[FAIL] --out requires a single plugin or --bundle mode", file=sys.stderr)
        return 1

    try:
        plugin_dirs = resolve_plugin_dirs(plugin_names=args.plugins, pack_all=args.all, defaults=defaults)
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    target_dir = Path(args.target_dir).expanduser().resolve()
    if not args.out:
        target_dir.mkdir(parents=True, exist_ok=True)

    if args.bundle:
        return _handle_bundle(args, plugin_dirs=plugin_dirs, target_dir=target_dir)

    return _handle_single(args, plugin_dirs=plugin_dirs, target_dir=target_dir)


def _handle_bundle(args: argparse.Namespace, *, plugin_dirs: list[Path], target_dir: Path) -> int:
    bundle_id = args.bundle_id or _build_auto_bundle_id(plugin_dirs)
    output_path = (
        Path(args.out).expanduser().resolve()
        if args.out
        else target_dir / f"{bundle_id}.neko-bundle"
    )
    try:
        result = core.build_bundle(
            plugin_dirs,
            output_path,
            bundle_id=bundle_id,
            package_name=args.package_name,
            package_description=args.package_description,
            version=args.version or "0.1.0",
            keep_staging=args.keep_staging,
            include_vendor=args.include_vendor,
        )
    except Exception as exc:
        print(f"[FAIL] bundle: {exc}", file=sys.stderr)
        return 1

    print_warnings(result.warnings)

    print(f"[OK] {result.plugin_id} -> {result.package_path}")
    print(f"  package_type={result.package_type}")
    print(f"  plugin_count={result.plugin_count}")
    print(f"  plugins={', '.join(result.plugin_ids)}")
    if result.staging_dir is not None:
        print(f"  staging_dir={result.staging_dir}")
        print(f"  staged_file_count={result.staged_file_count}")
        print(f"  profile_file_count={result.profile_file_count}")
    print("Completed: built=1, failed=0")
    return 0


def print_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        print(f"[WARN] {warning}", file=sys.stderr)


def _build_auto_bundle_id(plugin_dirs: list[Path]) -> str:
    names = sorted(item.name for item in plugin_dirs)
    bundle_id = "__".join(names)
    if len(bundle_id.encode("utf-8")) <= _MAX_AUTO_BUNDLE_ID_LEN:
        return bundle_id
    digest = hashlib.sha256("\0".join(names).encode("utf-8")).hexdigest()[:12]
    return f"bundle_{len(names)}plugins_{digest}"


def _handle_single(args: argparse.Namespace, *, plugin_dirs: list[Path], target_dir: Path) -> int:
    built_count = 0
    failed_count = 0

    for plugin_dir in plugin_dirs:
        output_path = (
            Path(args.out).expanduser().resolve()
            if args.out
            else target_dir / f"{plugin_dir.name}.neko-plugin"
        )
        try:
            result = core.build_plugin(
                plugin_dir, output_path, keep_staging=args.keep_staging, include_vendor=args.include_vendor,
            )
        except Exception as exc:
            failed_count += 1
            print(f"[FAIL] {plugin_dir.name}: {exc}", file=sys.stderr)
            continue

        print_warnings(result.warnings)

        built_count += 1
        print(f"[OK] {result.plugin_id} -> {result.package_path}")
        if result.staging_dir is not None:
            print(f"  staging_dir={result.staging_dir}")
            print(f"  staged_file_count={result.staged_file_count}")
            print(f"  profile_file_count={result.profile_file_count}")

    if failed_count:
        print(f"Completed with failures: built={built_count}, failed={failed_count}", file=sys.stderr)
        return 1

    print(f"Completed: built={built_count}, failed=0")
    return 0
