"""Inspect real shell script boundaries while expanding logical init calls for assertions."""

from __future__ import annotations

import json
from pathlib import Path
import re

_MANIFEST = Path(__file__).resolve().parents[2] / "frontend/app-shell/domain-sources.json"
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_RE = re.compile(r"""(<script\b(?:[^"'>]|"[^"]*"|'[^']*')*>)(.*?)</script\s*>""", re.I | re.S)
_ATTR_RE = re.compile(r"""\s+([^\s=/>]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?""")
_INIT = "/static/dist/app-shell/init.js"
_HOSTS = {"pet-all", "chat-all"}
_CLASSIC = {"", "text/javascript", "application/javascript"}


def _host_plan(host, plans):
    if plans is None:
        plans = json.loads(_MANIFEST.read_text(encoding="utf-8"))["hostPlans"]
    plan = plans.get(host)
    if not isinstance(plan, list) or not plan:
        raise ValueError(f"Missing host plan for {host}")
    seen = set()
    for index, step in enumerate(plan):
        if not isinstance(step, dict) or "after" not in step:
            raise ValueError(f"Invalid {host} stage {index}")
        after, domains = step["after"], step.get("domains")
        if (index == 0 and after is not None) or (
            index > 0 and (not isinstance(after, str) or not after or after in seen)
        ):
            raise ValueError(f"Invalid {host} dependency at stage {index}: {after!r}")
        if not isinstance(domains, list) or not domains or not all(
            isinstance(name, str) and name.strip() and "," not in name and name not in _HOSTS for name in domains
        ):
            raise ValueError(f"Invalid {host} domains at stage {index}")
        seen.add(after)
    return plan


def expand_init_domains(html: str, host_plans: dict | None = None) -> str:
    """Expand classic host steps at their actual marked predecessor, never by plan order alone.

    Standalone and comma-separated calls keep their own tag attributes. The
    optional plan map is for isolated tests of malformed script sequences.
    """
    plan = None
    stage = 0
    render = None
    seen_init = False
    seen_dependency = False

    def expand(match: re.Match[str]) -> str:
        nonlocal plan, stage, render, seen_init, seen_dependency
        tag = match.group()
        if match[2].strip():
            return tag
        attrs = {}
        for attr in _ATTR_RE.finditer(match[1]):
            key = attr[1].lower()
            raw = attr[2] or ""
            quoted = raw.startswith(("'", '"'))
            attrs[key] = raw[1:-1] if quoted else raw
            if key == "data-init-domain":
                start = attr.start(2) + int(quoted)
        src = re.split(r"[?#]", attrs.get("src", ""), maxsplit=1)[0]
        classic = (
            not ({"defer", "async", "nomodule"} & attrs.keys())
            and attrs.get("type", "").lower() in _CLASSIC
        )
        if src == _INIT and attrs.get("data-init-domain"):
            value = attrs["data-init-domain"]
            names = [name.strip() for name in value.split(",")]

            def tags(domains):
                return "\n".join(tag[:start] + name + tag[start + len(value):] for name in domains)

            if plan is not None:
                raise ValueError("Additional init.js after host entry")
            if not _HOSTS.intersection(names):
                seen_init = True
                return tags(names)
            if value not in _HOSTS or seen_init or seen_dependency or not classic:
                raise ValueError("Host init.js must be synchronous, alone and before its dependencies")
            plan = _host_plan(names[0], host_plans)
            render = tags
            stage = 1
            return tags(plan[0]["domains"])

        if not src or not classic or "data-shell-dependency" not in attrs:
            return tag
        seen_dependency = True
        if plan is None:
            return tag
        if stage >= len(plan) or src != plan[stage]["after"]:
            raise ValueError(f"Unexpected shell dependency {src} at stage {stage}")
        domains = plan[stage]["domains"]
        stage += 1
        return tag + "\n" + render(domains)

    result = _SCRIPT_RE.sub(expand, _COMMENT_RE.sub("", html))
    if plan is not None and stage != len(plan):
        raise ValueError(f"Missing shell dependency {plan[stage]['after']}")
    return result
