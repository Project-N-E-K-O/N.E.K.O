from functools import cache
import json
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
    return run_node_script(
        node,
        f"process.stdout.write(require({json.dumps(str(SOCKET_SOURCE_HELPER))}).readWebSocketSource());",
        cwd=ROOT, check=True, capture_output=True, timeout=60,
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


def _block_after(js: str, opener: str) -> str:
    """Return the brace-balanced body that follows ``opener``.

    CodeRabbit: ``split("}", 1)[0]`` truncates at the FIRST closing brace in the
    body -- a nested ``if {...}``, an object literal, even a ``}`` inside a
    string -- so the slice can shrink to a line or two and the assertions then
    pass by accident, or miss a real regression. Count braces instead, skipping
    those inside string literals and line comments.

    Two opener shapes are supported: one ending in ``{`` (scope = that block),
    and a plain statement (scope = the rest of its enclosing block). Both leave
    ``depth`` at 1. A TRUNCATED opener is neither -- ``"function foo("`` stops
    before the body brace, so the body's own ``{`` pushes depth to 2 and the
    scan runs past the function into everything that follows it (CodeRabbit
    caught two of these scoped to 1131 lines instead of 29, where the
    assertions could match an unrelated function). An opener with unbalanced
    parentheses is exactly that mistake, so reject it here rather than let a
    later reader rediscover it.
    """

    if opener.count("(") != opener.count(")"):
        raise AssertionError(
            f"opener has unbalanced parentheses, so it stops mid-signature "
            f"and the scan would overrun the block: {opener!r}"
        )
    rest = js.split(opener, 1)[1]
    depth = 1
    out = []
    quote = None
    i = 0
    while i < len(rest):
        ch = rest[i]
        if quote:
            if ch == "\\":
                out.append(rest[i : i + 2])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch == "/" and rest[i : i + 2] == "//":
            end = rest.find("\n", i)
            end = len(rest) if end == -1 else end
            out.append(rest[i:end])
            i = end
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return "".join(out)
        out.append(ch)
        i += 1
    raise AssertionError(f"unbalanced block after {opener!r}")


def _code_only(js: str) -> str:
    """Strip // line comments so 'does not do X' assertions test code, not prose.

    Several pins assert that a block does NOT call something; a comment
    explaining why it must not would otherwise trip them.
    """

    return "\n".join(line.split("//", 1)[0] for line in js.splitlines())
