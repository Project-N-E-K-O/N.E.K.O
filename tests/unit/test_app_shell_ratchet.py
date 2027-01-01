"""Exercise the actual page templates, including shared guide and optional theme scripts."""

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from tests.support.shell_template import expand_init_domains


ROOT = Path(__file__).resolve().parents[2]
INIT = "/static/dist/app-shell/init.js?v=slot-test"


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.tags.append(dict(attrs))


@pytest.mark.parametrize("template,host,limit", [("index.html", "pet-all", 158), ("chat.html", "chat-all", 52)])
@pytest.mark.parametrize("with_theme", [False, True])
@pytest.mark.parametrize("with_encounter", [False, True])
def test_rendered_shell_script_budget_and_sync_boundaries(template, host, limit, with_theme, with_encounter):
    # Count the real per-window click guide and optional theater. Both must fit
    # the original budget even when theme packages add their one extra script.
    env = Environment(loader=FileSystemLoader(ROOT), autoescape=select_autoescape(["html"]))
    html = env.get_template(f"templates/{template}").render(
        static_asset_version="slot-test",
        react_chat_asset_version="react-test",
        vrm_defaults={},
        request=object(),
        theme_packages_available=lambda _: with_theme,
        tutorial_encounter=with_encounter,
    )
    parser = _Scripts()
    parser.feed(html)
    parser.close()
    sources = [tag.get("src", "") for tag in parser.tags]
    assert sum(bool(src) for src in sources) <= limit + int(with_theme)
    scripts = [urlsplit(src).path for src in sources]
    assert scripts.count("/static/tutorial/encounter-host.js") == int(with_encounter)
    cover = "/static/tutorial/yui15/cover.js"
    assert scripts.count(cover) == int(with_encounter and host == "pet-all")
    if with_encounter:
        curtain = scripts.index("/static/tutorial/encounter-host.js")
        assert ("defer" in parser.tags[curtain]) == (host == "chat-all")
        if host == "pet-all":
            assert scripts.index(cover) < curtain
    assert scripts.count("/static/tutorial/yui15/chat.js") == 1
    assert scripts.count("/static/tutorial/click-guide/home.js") == 1
    for name in ("yui15/relay", "click-guide/state", "click-guide/opened-window"):
        assert scripts.count(f"/static/tutorial/{name}.js") == int(host == "pet-all")
    assert sum(src.startswith("/static/js/theme-packages.js?") for src in sources) == int(with_theme)
    assert all(not src.startswith("/static/app/") for src in sources)
    entries = [tag for tag in parser.tags if "data-init-domain" in tag]
    assert [entry["data-init-domain"] for entry in entries] == [host]
    assert entries[0].get("src") == INIT
    assert sum(urlsplit(src).path == urlsplit(INIT).path for src in sources) == 1
    # The startup cursor ignores stale static queries. The React release uses
    # its own version even when the rest of the app has not been rebuilt.
    for tag in parser.tags:
        if "data-shell-dependency" not in tag:
            continue
        url = urlsplit(tag["src"])
        assert not url.scheme and not url.netloc
        if url.path == "/static/react/neko-chat/neko-chat-window.iife.js":
            assert url.query == "v=react-test"
        else:
            assert url.query == urlsplit(INIT).query
    # The rendered page must still carry each real blocking dependency.
    assert 'data-init-domain="websocket"' in expand_init_domains(html)
