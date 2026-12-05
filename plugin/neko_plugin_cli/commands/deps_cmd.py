"""neko-plugin sync — materialize declared Python dependencies in vendor/.

A plugin with a uv.lock gets exactly what the lock pins, installed the way
the host installs it (hashes required, wheels only, no resolution).
"""
from __future__ import annotations

import argparse
import sys

from ..core.vendor_sync import sync_vendor
from ..paths import CliDefaults
from ._completers import PLUGIN_NAME_COMPLETER
from ._resolve import resolve_plugin_dir_candidate

def register(subparsers: argparse._SubParsersAction, *, defaults: CliDefaults) -> None:
    sync_parser = subparsers.add_parser(
        "sync",
        help=(
            "Sync vendor/ with the dependencies declared in pyproject.toml "
            "(exactly as pinned in uv.lock when the plugin has one)"
        ),
    )
    sync_plugin_arg = sync_parser.add_argument(
        "plugin",
        help="Plugin directory name or path",
    )
    sync_plugin_arg.complete = PLUGIN_NAME_COMPLETER  # type: ignore[attr-defined]
    sync_parser.add_argument(
        "--python",
        default=sys.executable,
        help=(
            "Target Python interpreter; uv installs the dependencies for it "
            "(falls back to its pip, with a warning, only when uv is not found)"
        ),
    )
    sync_parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove vendor/ before reinstalling (fresh sync)",
    )
    # Internal: syncs that only clean by default (precheck) keep a
    # hand-maintained vendor/ when no external dependency is declared.
    sync_parser.add_argument(
        "--keep-empty-vendor",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    sync_parser.set_defaults(handler=handle_sync, _defaults=defaults)


def handle_sync(args: argparse.Namespace) -> int:
    defaults: CliDefaults = args._defaults
    try:
        plugin_dir = resolve_plugin_dir_candidate(args.plugin, defaults=defaults)
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    return sync_vendor(
        plugin_dir, python=args.python, project_root=defaults.repo_root,
        clean=args.clean, discard_backups=getattr(args, "discard_backups", args.clean),
        clear_empty_vendor=getattr(
            args, "clear_empty_vendor", not getattr(args, "keep_empty_vendor", False)
        ),
        use_lock=True,
    )
