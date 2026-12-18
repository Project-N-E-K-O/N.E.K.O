"""Inspect external shell script order, independent of init tag grouping."""

from __future__ import annotations

import re

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_RE = re.compile(r"<script\b[^>]*>\s*</script\s*>", re.I)
_SRC_RE = re.compile(r"""(?<!\S)src\s*=\s*["']([^"'\s?#]+)""", re.I)
_DOMAIN_RE = re.compile(r"""(?<!\S)data-init-domain\s*=\s*(["'])(.*?)\1""", re.I | re.S)
_INIT = "/static/dist/app-shell/init.js"


def expand_init_domains(html: str) -> str:
    """Remove HTML comments and expand comma-separated shell init tags in place.

    Preserve the original attributes including the asset version. Native scripts
    and the contents of inline scripts are not shell initialization calls.
    """
    def expand(match: re.Match[str]) -> str:
        tag = match.group()
        src = _SRC_RE.search(tag)
        domains = _DOMAIN_RE.search(tag)
        if not src or src[1] != _INIT or not domains:
            return tag
        start, end = domains.span(2)
        return "\n".join(
            tag[:start] + name.strip() + tag[end:]
            for name in domains[2].split(",")
        )

    return _SCRIPT_RE.sub(expand, _COMMENT_RE.sub("", html))
