# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Which route of the built-in free service a request takes.

Whether a slot is the free service is its explicit choice (core API type
``free``, the ``free`` provider key as the request dialect, a worker started
for the free provider); callers decide that and pass it in. They never look at
the address for it.

The free service has two routes, and which one a request takes is the result
of our own region rewrite (``ConfigManager._adjust_free_api_url``): the free
profile's mainland address (``lanlan.tech``, StepFun / Doubao behind it) stays
for mainland users and becomes ``lanlan.app`` (Gemini behind it) everywhere
else; livestream mode replaces both with its own prefix. This module reads that
result back from the rewritten URL. It is the only reader: no other production
code compares a free-service address.
"""

from __future__ import annotations

from urllib.parse import urlparse

# The two routes (the values free_route_region returns).
FREE_ROUTE_MAINLAND = "mainland"
FREE_ROUTE_OVERSEAS = "overseas"

# The hosts the region rewrite produces for each route (ConfigManager._adjust_free_api_url).
_ROUTE_HOSTS: tuple[tuple[str, str], ...] = (
    ("lanlan.tech", FREE_ROUTE_MAINLAND),
    ("lanlan.app", FREE_ROUTE_OVERSEAS),
)
_DIRECT_TEXT_URLS = frozenset(f"https://www.{domain}/text/v1" for domain, _ in _ROUTE_HOSTS)


def is_direct_free_text_route(is_free: bool, url: str | None) -> bool:
    """Match only the built-in text endpoints, excluding livestream prefixes.

    A relay can keep the free dialect and model, even on a regional host.
    Region alone does not guarantee support for optional request fields.
    """
    return is_free and (url or "").strip().removesuffix("/") in _DIRECT_TEXT_URLS


def free_route_region(is_free: bool, url: str | None) -> str:
    """The free route (``mainland`` / ``overseas``) a free-service request at ``url`` takes.

    ``is_free`` is the caller's explicit "this slot is the free service".
    Returns ``""`` when it is not, and for a free URL on neither route (a
    livestream prefix, an unparsable value). ``url`` may lack a scheme.
    """
    if not is_free:
        return ""
    raw_url = str(url or "").strip()
    try:
        hostname = (urlparse(raw_url if "://" in raw_url else f"//{raw_url}").hostname or "").lower()
    except ValueError:
        return ""
    for domain, region in _ROUTE_HOSTS:
        if hostname == domain or hostname.endswith(f".{domain}"):
            return region
    return ""


def is_free_mainland_route(is_free: bool, url: str | None) -> bool:
    """The free service on its mainland route (StepFun / Doubao behind it)."""
    return free_route_region(is_free, url) == FREE_ROUTE_MAINLAND


def is_free_overseas_route(is_free: bool, url: str | None) -> bool:
    """The free service on its overseas route (Gemini behind it)."""
    return free_route_region(is_free, url) == FREE_ROUTE_OVERSEAS
