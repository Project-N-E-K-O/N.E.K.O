"""Read executable app-shell leaf fragments while keeping their source anchors."""

import json
from functools import cache
from pathlib import Path

from tests.node_harness import run_node_stdin


_ROOT = Path(__file__).resolve().parents[2]


@cache
def flat_domain_source(legacy_path: str | Path) -> str:
    """Resolve a legacy script and erase types, preserving comments for fixture slices."""
    script = (
        "const { flatDomainScript } = require('./tests/helpers/flat-domain-source.cjs');\n"
        f"process.stdout.write(flatDomainScript({json.dumps(str(legacy_path))}, "
        "{ preserveSource: true }));"
    )
    return run_node_stdin(
        "node",
        script,
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
