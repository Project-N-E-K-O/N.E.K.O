"""Contracts for grouped shell initialization in static template tests."""

from tests.support.shell_template import expand_init_domains


def test_expand_init_domains_keeps_order_duplicates_versions_and_other_attributes():
    prefix = '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
    html = prefix + 'data-init-domain="one, two,one" defer></script>'
    assert expand_init_domains(html).splitlines() == [
        prefix + f'data-init-domain="{domain}" defer></script>'
        for domain in ("one", "two", "one")
    ]


def test_expand_init_domains_ignores_comments_inline_code_and_unrelated_tags():
    native = '<script src="/static/other.js" data-init-domain="one,two"></script>'
    inline = "<script>const label = 'one,two';</script>"
    init = "<script data-init-domain='a,b' src='/static/dist/app-shell/init.js'></script>"
    assert expand_init_domains(f"<!--{init}-->{native}{inline}{init}") == (
        native + inline + init.replace("a,b", "a") + "\n" + init.replace("a,b", "b")
    )
