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

"""How long a text is, as a page counts it, and how much of it fits.

A page in a browser counts a string in UTF-16 code units (JavaScript's
``length``): a character outside the basic plane, as many an emoji is,
counts two. Every length the journal hands out (``size``, ``offset``) is
counted so, and every preview is cut so: Python's ``len`` counts code points,
which is less for such a text. A cut never leaves half of a pair behind.
"""

from __future__ import annotations


def units(text: str) -> int:
    """Return how many UTF-16 code units ``text`` is."""
    if text.isascii():
        return len(text)
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def head(text: str, most: int) -> str:
    """Return the beginning of ``text`` that is no more than ``most`` UTF-16 code units."""
    if most <= 0:
        return ""
    if len(text) * 2 <= most or units(text) <= most:
        return text
    return text.encode("utf-16-le", "surrogatepass")[: most * 2].decode("utf-16-le", "ignore")


def tail(text: str, most: int) -> str:
    """Return the end of ``text`` that is no more than ``most`` UTF-16 code units."""
    if most <= 0:
        return ""
    if len(text) * 2 <= most or units(text) <= most:
        return text
    return text.encode("utf-16-le", "surrogatepass")[-most * 2 :].decode("utf-16-le", "ignore")
