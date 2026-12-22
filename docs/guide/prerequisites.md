# Prerequisites

## Required for source development

| Tool | Requirement | Source |
| --- | --- | --- |
| Python | exactly 3.11.x | `pyproject.toml` |
| uv | a current compatible release | `uv.lock` and workflows |
| Git | a maintained release | repository operations |
| Node.js + npm | Node.js 22.x from 22.12.0, or 24 and later | Root `package.json` |

Install Python dependencies with `uv sync`. Use `npm ci` at the repository root for the frontend workspaces. The VitePress site has a separate lockfile. Run `npm ci` in `docs/` only when working on that site.

## Feature-specific tools

- Docker Engine + Compose for containers
- Steam client/SDK environment for Steam integration tests
- Platform build dependencies for Nuitka/Electron packaging
- A Chromium-based browser installed on the machine (Chrome, Edge, Brave, or Chromium) for the Agent's browser control. The application ships no browser and downloads none; without one, browser control reports that no usable browser was found
- Playwright Chromium for the frontend and e2e tests only (`uv run playwright install chromium`); running the application needs nothing installed through Playwright
- Provider credentials only for runtime paths or tests that call those providers

A free route may exist in current provider data, but availability and limits are external state, not a development prerequisite or documentation promise.

Use a case-preserving filesystem, enable long paths on Windows, and keep the checkout writable. Model preparation, frontend builds, tests, and packaging create local artifacts.
