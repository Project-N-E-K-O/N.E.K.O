import hashlib
import json
import re
from pathlib import Path

import pytest

from tests.helpers.npm_workspace import locked_workspace_version


PROJECT_ROOT = Path(__file__).resolve().parents[2]
PURIFY_JS = PROJECT_ROOT / "static" / "libs" / "purify.js"
NOTICES_MD = PROJECT_ROOT / "static" / "libs" / "THIRD_PARTY_NOTICES.md"
DOMPURIFY_LICENSE = PROJECT_ROOT / "static" / "libs" / "licenses" / "DOMPURIFY.LICENSE"
PLUGIN_WORKSPACE = "frontend/plugin-manager"
COOKIES_LOGIN_TEMPLATE = PROJECT_ROOT / "templates" / "cookies_login.html"


@pytest.mark.unit
def test_vendored_dompurify_matches_lockfile_version_and_provenance_notices():
    expected_version = locked_workspace_version(PLUGIN_WORKSPACE, "dompurify")

    purify_text = PURIFY_JS.read_text(encoding="utf-8")
    purify_bytes = PURIFY_JS.read_bytes()
    actual_sha256 = hashlib.sha256(purify_bytes).hexdigest()

    version_match = re.search(r"DOMPurify\.version\s*=\s*['\"]([^'\"]+)['\"]", purify_text)
    assert version_match is not None, "DOMPurify.version assignment missing from static/libs/purify.js"
    assert version_match.group(1) == expected_version
    assert f"DOMPurify {expected_version}" in purify_text.splitlines()[0]

    notices = NOTICES_MD.read_text(encoding="utf-8")
    assert "## dompurify" in notices
    dompurify_section = notices.split("## dompurify", 1)[1].split("\n## ", 1)[0]
    assert "`purify.js`" in dompurify_section
    assert f"`{expected_version}`" in dompurify_section
    assert actual_sha256 in dompurify_section

    assert DOMPURIFY_LICENSE.is_file()
    assert "Apache License" in DOMPURIFY_LICENSE.read_text(encoding="utf-8")


@pytest.mark.unit
def test_cookies_login_template_cache_busts_vendored_purify():
    expected_version = locked_workspace_version(PLUGIN_WORKSPACE, "dompurify")
    actual_sha256_prefix = hashlib.sha256(PURIFY_JS.read_bytes()).hexdigest()[:12]
    template = COOKIES_LOGIN_TEMPLATE.read_text(encoding="utf-8")
    assert f'<script src="/static/libs/purify.js?v={expected_version}-{actual_sha256_prefix}"></script>' in template


@pytest.mark.unit
@pytest.mark.parametrize(
    "copies,expected,error",
    [
        ({"node_modules": "3.5.0"}, "3.5.0", None),
        ({"node_modules": "3.5.0", "frontend/node_modules": "3.5.1"}, "3.5.1", None),
        ({"node_modules": "3.5.0", "frontend/plugin-manager/node_modules": "3.5.2"}, "3.5.2", None),
        ({"node_modules": "3.5.0", "frontend/plugin-manager/node_modules": ""}, None, "Missing version"),
        ({"frontend/app-shell/node_modules": "3.5.0"}, None, "No locked dompurify"),
    ],
)
def test_workspace_lock_prefers_nearest_dompurify(tmp_path, copies, expected, error):
    project = tmp_path / PLUGIN_WORKSPACE
    project.mkdir(parents=True)
    metadata = {"dependencies": {"dompurify": "^3.5.0"}}
    (project / "package.json").write_text(json.dumps(metadata), encoding="utf-8")
    packages = {PLUGIN_WORKSPACE: metadata}
    packages.update({f"{folder}/dompurify": {"version": version} for folder, version in copies.items()})
    lock = tmp_path / "package-lock.json"
    lock.write_text(json.dumps({"packages": packages}), encoding="utf-8")
    if error:
        with pytest.raises(AssertionError, match=error):
            locked_workspace_version(PLUGIN_WORKSPACE, "dompurify", root=tmp_path)
    else:
        assert locked_workspace_version(PLUGIN_WORKSPACE, "dompurify", root=tmp_path) == expected


@pytest.mark.unit
def test_workspace_lock_rejects_stale_dependency_declaration(tmp_path):
    project = tmp_path / PLUGIN_WORKSPACE
    project.mkdir(parents=True)
    (project / "package.json").write_text('{"dependencies":{"dompurify":"^3.5.0"}}', encoding="utf-8")
    packages = {
        PLUGIN_WORKSPACE: {"dependencies": {"dompurify": "^3.4.0"}},
        "node_modules/dompurify": {"version": "3.5.0"},
    }
    (tmp_path / "package-lock.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    with pytest.raises(AssertionError, match="differs from the root lockfile"):
        locked_workspace_version(PLUGIN_WORKSPACE, "dompurify", root=tmp_path)
