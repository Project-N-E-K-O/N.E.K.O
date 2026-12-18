from functools import cache
import re
import shutil
import subprocess
from pathlib import Path
import pytest
from tests.node_harness import run_node_script
from tests.static_app_parts import read_js_parts

ROOT = Path(__file__).resolve().parents[2]
SOCKET_SOURCE_HELPER = ROOT / "tests" / "support" / "websocket-source.cjs"
WEBSOCKET_DIR = ROOT / "frontend" / "app-shell" / "src" / "websocket"


@cache
def read_websocket_source() -> str:
    """TS source in manifest order, including every domain handler."""
    return read_js_parts(ROOT / "static/app/app-websocket.js", contract_view=False)


def websocket_handlers() -> dict[str, str]:
    """Resolve table methods and visit aliases to their actual implementations."""
    handlers: dict[str, str] = {}
    method = re.compile(
        r"^        ([a-z][a-z0-9_]*)\([^\n)]*\) \{(.*?)^        \},",
        re.MULTILINE | re.DOTALL,
    )
    for file in sorted((WEBSOCKET_DIR / "handlers").glob("*.ts")):
        if file.name.endswith(".test.ts"):
            continue
        source = file.read_text(encoding="utf-8")
        for name, body in method.findall(source):
            assert name not in handlers, f"Duplicate WebSocket handler for {name}"
            handlers[name] = body
        for name in re.findall(r"^        (visit_[a-z_]+): handleVisitFrame,", source, re.M):
            assert name not in handlers, f"Duplicate WebSocket handler for {name}"
            handlers[name] = source.split("function handleVisitFrame(", 1)[1].split("\n    }", 1)[0]
    return handlers


@cache
def read_websocket_js() -> str:
    """Type-erased source for legacy tests which execute short slices in Node."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required to execute WebSocket JS fragments")
    return subprocess.run(
        [node, "-e", "process.stdout.write(require(process.argv[1]).readWebSocketSource())",
         str(SOCKET_SOURCE_HELPER)],
        cwd=ROOT, check=True, encoding="utf-8", capture_output=True, timeout=60,
    ).stdout


def _run_settings_node_harness(script: str) -> subprocess.CompletedProcess[str]:
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node is not installed; skipping app-settings harness test")
    # run_node_script writes the script to a temp file: node -e would put the
    # whole harness on the command line, which Windows refuses past 32767
    # characters and which encodes under the locale codec rather than UTF-8.
    return run_node_script(
        node_path,
        script,
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        # These harnesses only simulate windows, storage and fetch in memory:
        # running one again repeats nothing outside node, so a runner stall
        # after the script started gets one more run instead of failing the PR.
        rerun_safe=True,
    )
