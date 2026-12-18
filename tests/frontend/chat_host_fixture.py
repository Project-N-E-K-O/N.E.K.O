"""Bundle a browser fixture without publishing private chat-host state in the app."""

from functools import cache
from pathlib import Path
import subprocess


@cache
def chat_host_fixture() -> bytes:
    """Build in memory with the same aliases, target and IIFE format as app-shell."""
    return subprocess.run(
        ["node", "--input-type=module", "-e", """
            import { build } from 'vite';
            import { createEntryViteConfig } from './scripts/build.mjs';
            const config = createEntryViteConfig({
                entry: '../../tests/frontend/chat_host_fixture.ts',
                globalName: 'chatHostFixture',
                fileName: 'chat-host-fixture.js',
            }, { logLevel: 'silent' });
            config.build.write = false;
            const result = await build(config);
            process.stdout.write((Array.isArray(result) ? result[0] : result).output[0].code);
        """],
        check=True,
        stdout=subprocess.PIPE,
        cwd=Path(__file__).resolve().parents[2] / "frontend" / "app-shell",
        timeout=60,
    ).stdout
