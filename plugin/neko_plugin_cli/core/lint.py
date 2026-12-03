"""Local ruff lint invocation matching the Market CI workflows.

The CI workflows (``.github/workflows/plugin-market-verify.yml`` and
``plugin-market-release.yml``) run ruff with a pinned version and a fixed
argument list. The CLI ``lint`` command uses :func:`ruff_command`, and
``precheck`` runs that command as its lint stage. A unit test checks that
the local invocation matches the commands in both workflows.

Publishing shares the version and rules, while retaining its gitignore
behavior and extra exclusions for dependency-sync work directories. It runs
ruff from the plugin directory so those exclusions and the gitignore files
apply from there, and passes ``first_party_from_cwd=False`` so that the
directory does not change how imports are sorted (see :func:`ruff_command`).

The library layer (``core/``) never imports the commands layer, so this
module stays free of CLI dependencies.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# A uv executable to run ruff with (``uv tool run``) instead of ``uvx`` on
# PATH. Packaged N.E.K.O. builds set it to the uv they prepare, which comes
# without a ``uvx``; elsewhere it is unset and the Market CI command is used.
UV_EXECUTABLE_ENV = "NEKO_PLUGIN_UV"


@dataclass(frozen=True)
class RuffLintSpec:
    """Pinned ruff version and rule arguments shared by lint and publish."""

    version: str
    args: tuple[str, ...]


RUFF_LINT_SPEC = RuffLintSpec(
    version="0.12.4",
    args=(
        "--target-version",
        "py311",
        "--line-length",
        "120",
        "--select",
        "E4,E7,E9,F,I",
    ),
)


def ruff_command(
    target: str | Path,
    *,
    respect_gitignore: bool = False,
    extra_excludes: tuple[str, ...] = (),
    first_party_from_cwd: bool = True,
) -> list[str]:
    """Use the shared rules with the caller's existing file-selection policy.

    With ``--isolated`` ruff's ``src`` defaults to the working directory (and
    its ``src/``), so modules found there sort as first-party. Market CI runs
    from a workspace root that holds none of the plugin's modules. A caller
    that runs ruff from inside the plugin passes ``first_party_from_cwd=False``
    to set ``src`` to nothing: the plugin's own top-level modules then sort as
    third-party, as in CI. The file's own package stays first-party either
    way, since ruff finds it from the file's location.
    """
    uv = os.environ.get(UV_EXECUTABLE_ENV)
    return [
        *([uv, "tool", "run"] if uv else ["uvx"]),
        f"ruff=={RUFF_LINT_SPEC.version}",
        "check",
        "--ignore-noqa",
        "--isolated",
        *([] if first_party_from_cwd else ["--config", "src = []"]),
        *([] if respect_gitignore else ["--no-respect-gitignore"]),
        *RUFF_LINT_SPEC.args,
        "--exclude",
        ",".join(("vendor", *extra_excludes)),
        str(target),
    ]
