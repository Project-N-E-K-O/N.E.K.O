"""Bundle a browser fixture without publishing private chat-host state in the app."""

from functools import cache
from pathlib import Path

from tests.node_harness import run_node_stdin


@cache
def chat_host_fixture() -> bytes:
    """Build in memory with the same aliases, target and IIFE format as app-shell."""
    # The stdin entry resolves both imports relative to the app-shell package.
    return run_node_stdin(
        "node",
        """
        (async () => {
            const { build } = await import('vite');
            const { createEntryViteConfig } = await import('./scripts/build.mjs');
            const config = createEntryViteConfig({
                entry: '../../tests/frontend/chat_host_fixture.ts',
                globalName: 'chatHostFixture',
                fileName: 'chat-host-fixture.js',
            }, { logLevel: 'silent' });
            config.build.write = false;
            const result = await build(config);
            process.stdout.write((Array.isArray(result) ? result[0] : result).output[0].code);
        })().catch(error => { console.error(error); process.exitCode = 1; });
        """,
        check=True,
        capture_output=True,
        cwd=Path(__file__).resolve().parents[2] / "frontend" / "app-shell",
        timeout=60,
    ).stdout.encode("utf-8")
