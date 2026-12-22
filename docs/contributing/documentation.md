# Documentation Maintenance

Project N.E.K.O. documentation is part of the product contract. Keep it close to the code it explains, state what kind of document it is, and avoid copying volatile facts into multiple pages.

## Documentation layers

| Layer | Purpose | Location |
| --- | --- | --- |
| User and developer guides | Supported setup and common workflows | `guide/`, `config/`, `deployment/`, `frontend/`, `plugins/` |
| Architecture and API reference | Current code-backed contracts | `architecture/`, `modules/`, `api/` |
| Contributor rules | Repository-wide development and validation rules | `contributing/` |
| Project records | Design decisions, benchmark snapshots, and SDK change notes | `design/`, `benchmarks/`, `changelog/` |
| Agent guides for plugins | Condensed copy of the plugin guide, put into every new plugin project | `.agent/skills/neko-plugin/`, `plugin/neko_plugin_cli/templates/agent_guides/` |
| Component-owned docs | Detailed documentation maintained with one component | For example `plugin/neko_plugin_cli/docs/` |

The [Project Records](/records/) section is evidence and context, not a substitute for current code, tests, or accepted issues.

## Canonical-source rule

Choose one canonical page for each fact:

- behavior and public contracts belong in the owning guide, architecture page, or API page;
- repository process belongs in `contributing/`;
- implementation rationale and dated measurements belong in project records;
- component-specific workflows belong beside that component;
- active future work belongs in accepted issues or the maintained project board.

Link to the canonical page instead of copying command lists, provider tables, version claims, or roadmap promises. A translated page mirrors the canonical meaning; it does not become an independent specification.

## Plugin documentation

There are two sets of plugin documentation, for two readers:

- [`docs/plugins`](/plugins/) is **canonical for plugin authors**. Every public contract of the SDK, `plugin.toml`, the CLI, and the runtime has one owner page there.
- The agent kit is the **condensed copy** for coding agents: the skill in `.agent/skills/neko-plugin/` and the templates `AGENTS.md.tmpl` and `CLAUDE.md.tmpl`. `neko-plugin init` and the Plugin forge copy it into each new plugin, where there is no N.E.K.O checkout.

Rules:

1. A change of a plugin contract updates both in the same pull request: the owner page and the kit file that condenses it. Docstrings of the SDK, the texts of `neko-plugin check`, and the scaffold templates count as part of the contract too.
2. Nothing is documented only in the kit. Write it on the owner page first, then add the short form.
3. Each kit reference names the pages it condenses. It contains no bare repository paths, only GitHub links, `<plugin_dir>`, or a section marked `[checkout only]`. The ten hard constraints keep their numbers and titles: `neko-plugin check` refers to them by number.
4. After an edit of the kit, run `plugin/tests/unit/test_neko_plugin_agent_guides.py`, `test_neko_plugin_agent_error_texts.py`, and `test_neko_plugin_cli_agent_kit.py`. Raise `__version__` in `plugin/neko_plugin_cli/__init__.py` when the kit changes in substance. Only then does `check` tell authors that their copy is old.
5. Host internals do not go into `docs/plugins`. They belong in `docs/design/` or in the maintainer skill `.agent/skills/plugin-host-pitfalls/`.

## Status language

Every plan or record must make its authority clear near the beginning:

- **Current contract** — behavior that current code and tests enforce.
- **Implemented design record** — rationale for shipped behavior; later code may supersede details.
- **Proposal** — not approved or implemented merely because the file exists.
- **Historical snapshot** — dated evidence that must not be read as current behavior.
- **Deprecated** — retained only for migration or archaeology.

Avoid vague labels such as “phase 2 soon” or “future version” without an owner and authoritative tracking link.

## Languages

The documentation site has English, Simplified Chinese, and Japanese navigation. Not every project record is translated. The locale switcher falls back to the locale home when a matching page does not exist.

When changing a mirrored guide:

1. update all existing mirrors in the same change;
2. preserve code identifiers, paths, placeholders, and warning meaning;
3. do not invent a translated page solely to hide missing coverage;
4. note intentional language-only records in the nearest index.

The runtime UI's eight-locale rule is separate and remains mandatory for user-visible locale keys.

The root `README.MD` is the English repository README. `docs/README_zh-CN.md`, `docs/README_ja.md`, `docs/README_ru.md`, and `docs/README_ko.md` are its translations, and `docs/README_en.md` only redirects old links to the root README. Update all translations in the same change as the root README. They are intentionally excluded from the VitePress build and should not be used as site navigation pages.

## Links and paths

- Use site-root links such as `/plugins/quick-start` for VitePress pages.
- For repository files outside the documentation site, use a full GitHub `blob` URL; do not use relative-up (`../`) links.
- Keep established routes stable. If a move is necessary, add a redirect or compatibility page and update inbound references.
- Do not link generated files, local worktrees, temporary reports, private logs, or unmerged PR branches as permanent documentation.

## Review checklist

Before submitting documentation changes:

1. confirm the described behavior against current code and tests;
2. remove secrets, raw user content, machine-specific paths, and temporary evidence;
3. check all existing language mirrors;
4. run the documentation build from `docs/` with `npm ci` and `npm run build`;
5. run relevant code checks when the documentation changes a public contract or example;
6. ensure the PR is focused and does not stack unrelated documentation work.
