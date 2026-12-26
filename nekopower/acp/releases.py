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

"""Which versions of the agents of other makers the host installs, and what each file of them is.

Data, checked in: the page of a kind installs exactly these (design ``02``,
section 9.4), and nothing asks a registry what there is while the product
runs. They are the versions each kind was tried with on a real computer
(``catalog.Kind.verified``).

``scripts/check_agent_releases.py`` prints this table for other versions from
what the npm registry and nodejs.org publish, and refuses where an adapter
needs a package that is not among those listed here.

The packages of an adapter are the ones its program can reach and no others:
what npm would install beside them is never loaded.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

# Where the packages are fetched from, tried in this order: npm, then the mirror of it that is reachable where npm is
# slow. They serve the same files; what each has to hash to is npm's own word, whichever answered.
NPM_HOSTS = ("https://registry.npmjs.org", "https://registry.npmmirror.com")
NODE_HOSTS = ("https://nodejs.org/dist", "https://registry.npmmirror.com/-/binary/node")

# The oldest systems the Node below runs on (its BUILDING.md); on an older one, and on a Linux of another C library,
# nothing is offered.
MIN_MACOS = 14
MIN_GLIBC = (2, 28)


@dataclass(frozen=True, slots=True)
class Package:
    """One package of the npm registry: a file, and what is in it."""

    name: str
    version: str
    # Of the file, and of what is in it, in bytes.
    size: int
    unpacked: int
    # As the registry has it: ``sha512-`` and the hash in base64.
    integrity: str

    @property
    def path(self) -> str:
        """Return where the file is below a registry."""
        return f"{self.name}/-/{self.name.rpartition('/')[2]}-{self.version}.tgz"

    @property
    def digest(self) -> str:
        """Return its SHA-512 in hexadecimal."""
        return base64.b64decode(self.integrity.removeprefix("sha512-")).hex()


@dataclass(frozen=True, slots=True)
class NodeBuild:
    """A release of Node for one platform. Only the program itself is kept of it."""

    file: str
    size: int
    # Of the program alone.
    unpacked: int
    sha256: str


@dataclass(frozen=True, slots=True)
class Release:
    """What is installed of one kind."""

    # What ``Kind.min_version`` is about: the adapter, or the program where it speaks ACP itself.
    version: str
    # For each platform the package its program is in, and where in it.
    platforms: Mapping[str, tuple[Package, str]]
    # What ``Requires.min_version`` is about: the program an adapter drives.
    engine: str = ""
    # The packages that are the same on every platform.
    common: tuple[Package, ...] = ()
    # The adapter: a script Node runs, below ``node_modules``. Empty: the program is started itself.
    script: str = ""
    # The variable the adapter is told by where the program is.
    variable: str = ""
    # What keeps it from putting another version in its own place: variables, and settings of it (``Cautious.settings``).
    env: Mapping[str, str] = field(default_factory=dict)
    settings: Mapping[str, Any] = field(default_factory=dict)

    @property
    def name(self) -> str:
        """Return the name of its directory: another one as soon as anything of it is another version."""
        return f"{self.version}_{self.engine}" if self.engine else self.version

    @property
    def adapter_name(self) -> str:
        """Return the same of its adapter alone, which drives a program that is there already (``desktop.py``)."""
        return f"{self.version}_desktop"

    @property
    def shown(self) -> str:
        """Return the version the user knows it by."""
        return self.engine or self.version

    def packages(self, tag: str) -> tuple[Package, ...]:
        """Return every package of it for a platform, the large one last."""
        return (*self.common, self.platforms[tag][0])


NODE_VERSION = "24.24.0"
NODE_BUILDS: Mapping[str, NodeBuild] = MappingProxyType({
    "win-x64": NodeBuild(
        "node-v24.24.0-win-x64.zip", size=37_858_374, unpacked=91_081_032,
        sha256="97cde0e6f2bfc44422cdb37ea507ca06f257b8bd70852ee532d44684e46561fc",
    ),
    "win-arm64": NodeBuild(
        "node-v24.24.0-win-arm64.zip", size=33_985_219, unpacked=80_497_992,
        sha256="e182bd1026a6811c5ef22d8380dcc0bbb78006f752ee911f830f9b418e0da22f",
    ),
    # How large the program is of these four is not published: about so much.
    "macos-x64": NodeBuild(
        "node-v24.24.0-darwin-x64.tar.gz", size=54_598_457, unpacked=125_000_000,
        sha256="584e8ea7a28ae61bd74d550c23883026b6febf7c0def35588a0ff62128875272",
    ),
    "macos-arm64": NodeBuild(
        "node-v24.24.0-darwin-arm64.tar.gz", size=53_188_409, unpacked=125_000_000,
        sha256="a729e07b7a04780eaf657544ab0a6d6c25a64a06f835cbc4caf50d9fe4126e14",
    ),
    "linux-x64": NodeBuild(
        "node-v24.24.0-linux-x64.tar.gz", size=58_536_341, unpacked=125_000_000,
        sha256="dde10a3a9dc4b3a942ecd0aef322dd9ed3ad869eebe7988cfba8101efd6ea937",
    ),
    "linux-arm64": NodeBuild(
        "node-v24.24.0-linux-arm64.tar.gz", size=58_151_492, unpacked=125_000_000,
        sha256="b6f6681e3560e4d61ffbcd6686e25640624276f4b6b28015647bbeee0fb9a5a8",
    ),
})

RELEASES: Mapping[str, Release] = MappingProxyType({
    "codex": Release(
        version="2.17.0",
        engine="0.179.0",
        # One file, with everything it needs in it.
        common=(Package(
            "@agentclientprotocol/codex-acp", "2.17.0", size=482_001, unpacked=2_473_338,
            integrity="sha512-7Xnm2t5fqT2pU3TIzHA1Mck4mZj6yBHO+N0I0JssANxXnmAYG18YSG09BwoY055tFdTAJ+3GHi1RcxO4c1lREA==",
        ),),
        platforms={
            "win-x64": (Package(
                "@openai/codex", "0.179.0-win32-x64", size=171_569_812, unpacked=508_839_543,
                integrity="sha512-+5PWoSzczP4pq5IiBTSSyQme0kbpYBRYqKbpZ8lxkH3InEa93WlHhYEAJ/yWem1zE2/YboHeF4hgoSC8Aj+mdg==",
            ), "vendor/x86_64-pc-windows-msvc/bin/codex.exe"),
            "win-arm64": (Package(
                "@openai/codex", "0.179.0-win32-arm64", size=159_453_228, unpacked=439_162_999,
                integrity="sha512-qD1noukqopmXQG7PXztLkEGFQGVZGck+AsR5wOgyzHL3nmSHzTkD58IEh1eFwHCOuj4fYcTdLDno6lqc1d51hQ==",
            ), "vendor/aarch64-pc-windows-msvc/bin/codex.exe"),
            "macos-x64": (Package(
                "@openai/codex", "0.179.0-darwin-x64", size=157_476_698, unpacked=408_195_942,
                integrity="sha512-k0UcN5+YNcOD7MsRSP8mhhKRid82/rRrsIRgEmxRv2rm6pek7rOQVFe7uwWyCLpQPQt+H2xpKC+u1oYSHaNSkQ==",
            ), "vendor/x86_64-apple-darwin/bin/codex"),
            "macos-arm64": (Package(
                "@openai/codex", "0.179.0-darwin-arm64", size=146_070_789, unpacked=384_559_598,
                integrity="sha512-JOzMa/uSwC1HH4qnyNtWF9Mr5cwjF1ZEyC+JlahIja13aBw8K1rEKdSJhYSUddG2aprUwlaIPHAtjs8QSQjnMg==",
            ), "vendor/aarch64-apple-darwin/bin/codex"),
            "linux-x64": (Package(
                "@openai/codex", "0.179.0-linux-x64", size=161_972_582, unpacked=432_916_458,
                integrity="sha512-4+3scHuHLyLkwveuIEifTvBeNJq+P66Y1S/e/b6DhJ07egobs0yjfLqDt4eLgrKHqGjjZOZGPC7D6ExlGWBMqA==",
            ), "vendor/x86_64-unknown-linux-musl/bin/codex"),
            "linux-arm64": (Package(
                "@openai/codex", "0.179.0-linux-arm64", size=164_365_594, unpacked=433_310_532,
                integrity="sha512-lC8ru79BqsM45MgS5GD7oRYKucRp7KrKrSPkk9WMecOZPJ2M9HQc/RAHn7kujvevS5UDQG1d+eBAExAvL9jTzg==",
            ), "vendor/aarch64-unknown-linux-musl/bin/codex"),
        },
        script="@agentclientprotocol/codex-acp/dist/index.js",
        variable="CODEX_PATH",
        settings={"check_for_update_on_startup": False},
    ),
    "claude-code": Release(
        version="0.119.2",
        engine="2.1.355",
        common=(
            Package(
                "@agentclientprotocol/claude-agent-acp", "0.119.2", size=1_019_363, unpacked=3_869_012,
                integrity="sha512-q8WvXvC+k6AbGw42kZhDe05TSTZ6PlADdm2OAblvc8RBarMNDTuv3ck0i1QEEAqTHgMkKqExh2tk/KzudGTz9g==",
            ),
            Package(
                "@agentclientprotocol/sdk", "2.15.0", size=768_657, unpacked=5_550_982,
                integrity="sha512-mB6TH8bRutv8sIO6/nfUzPbTGU+8wYgrK/YCl77CZppBw+LJngYIWVqho5W5ZdkUc7gApjw973HrRIAwfu6Cbg==",
            ),
            Package(
                "zod", "4.6.7", size=1_141_941, unpacked=6_148_944,
                integrity="sha512-g8W2D2kU6a8untc053fX1uVBKzM7yqAxW/3zwk83+6RyF2+SKOuV+c0wBDhUwzV1PaGapmZH+rmcUzPf+3CGwg==",
            ),
            Package(
                "diff", "9.0.0", size=152_500, unpacked=615_597,
                integrity="sha512-svtcdpS8CgJyqAjEQIXdb3OjhFVVYjzGAPO8WGCmRbrml64SPw/jJD4GoE98aR7r25A0XcgrK3F02yw9R/vhQw==",
            ),
            Package(
                "@anthropic-ai/claude-agent-sdk", "0.3.355", size=1_716_941, unpacked=5_737_753,
                integrity="sha512-17eq37sz6AMnrKjmIcFA840LZX6lUFTYk2NGNtoKPH9zwTeKXs7GkROWNV7lpC8ipIfGERQ/ZhNA8YwKsyfyxQ==",
            ),
        ),
        platforms={
            "win-x64": (Package(
                "@anthropic-ai/claude-code-win32-x64", "2.1.355", size=168_588_641, unpacked=328_425_689,
                integrity="sha512-at4E9QCpyNIKHVGQaMSfF/vRqMBvYmGGJvbS3QCBhNERi7WD8ACch9WwEgA2im2AQBnBM/UJ+8gC/aQT1yETkA==",
            ), "claude.exe"),
            "win-arm64": (Package(
                "@anthropic-ai/claude-code-win32-arm64", "2.1.355", size=169_688_743, unpacked=348_789_473,
                integrity="sha512-4+2WmXAsIcMwoLFdHmE3PNedcHAsLCmxk+VIX/CBix7mvG1LdDzOo9QECRAnUfMdOH52wPRcf+7698Mc9/yflQ==",
            ), "claude.exe"),
            "macos-x64": (Package(
                "@anthropic-ai/claude-code-darwin-x64", "2.1.355", size=159_626_946, unpacked=318_132_937,
                integrity="sha512-jZlRYODpaazONy7SpzXKUgBiLgJcXHzoyf696PS2Lkmw16mOaVNdOqI5kFrUT/4Fh/g+kf91l7GKHHog+5e+HA==",
            ), "claude"),
            "macos-arm64": (Package(
                "@anthropic-ai/claude-code-darwin-arm64", "2.1.355", size=160_521_649, unpacked=339_612_561,
                integrity="sha512-ISdNLMtRsLcnl7UAvXSjQNzMf7Zbl6U6bHNPFeGc36FY73GjFMuddNB25Nwm5YNOb7rkttO/3jzqhFRGRRw8Ag==",
            ), "claude"),
            "linux-x64": (Package(
                "@anthropic-ai/claude-code-linux-x64", "2.1.355", size=165_695_751, unpacked=326_362_362,
                integrity="sha512-CSrXimA9mQr3AwlocgHq2Z0lIgEx23ISql434RXyrbVCVShcg5UWKJc0whjK9r5rrqsnTHjNV8lUPGOm6u+tjQ==",
            ), "claude"),
            "linux-arm64": (Package(
                "@anthropic-ai/claude-code-linux-arm64", "2.1.355", size=170_239_466, unpacked=350_546_074,
                integrity="sha512-gNPofWp8akdE9/EkbIW+KE+Ib1lLcmmFZ0DatuU1LU4JxlPlVY8omN4Oxq/JfhqzUgCao64spdrxzQCP3jqxag==",
            ), "claude"),
        },
        script="@agentclientprotocol/claude-agent-acp/dist/index.js",
        variable="CLAUDE_CODE_EXECUTABLE",
        env={"DISABLE_AUTOUPDATER": "1"},
    ),
    "opencode": Release(
        version="2.6.7",
        # Of the two for x64 the one that runs on every processor; the other needs AVX2.
        platforms={
            "win-x64": (Package(
                "@opencode/cli-windows-x64-baseline", "2.6.7", size=131_326_814, unpacked=273_401_511,
                integrity="sha512-wbskb9LVWtXWLuyiL3G3SFfGY+U5UNkJQUcnAKLUFTZlRD+5yGei1woTp52zquZ+f1OUZQbzhAEclFU71gx45A==",
            ), "bin/opencode.exe"),
            "win-arm64": (Package(
                "@opencode/cli-windows-arm64", "2.6.7", size=124_010_972, unpacked=250_306_210,
                integrity="sha512-gcRJzo5ijEy67uIDvg8/V1rLeZfE1vKJUQvmkmebjAZ+Exkk0qwYUv3MCRN+AWGZHLalP5plBfreH8TLF9CR1Q==",
            ), "bin/opencode.exe"),
            "macos-x64": (Package(
                "@opencode/cli-darwin-x64-baseline", "2.6.7", size=114_002_099, unpacked=237_843_579,
                integrity="sha512-OninPXgdL/9Dl5TYxPAC7LNoG4oyUUycE7+nJnsF3IvO9ahh8ZWfHxdOE8lRdI8X8Ylqmd7YzGg+PZgbXHSPZw==",
            ), "bin/opencode"),
            "macos-arm64": (Package(
                "@opencode/cli-darwin-arm64", "2.6.7", size=113_754_522, unpacked=234_697_878,
                integrity="sha512-mgAUxpX7mVpQRyMUaEFw2/bZI6GiVSr56aCCEShJGHRB+AYIG9bZhj/+v4VCITClBbUVKxu8PV1Q6F2tWAYtHw==",
            ), "bin/opencode"),
            "linux-x64": (Package(
                "@opencode/cli-linux-x64-baseline", "2.6.7", size=129_175_642, unpacked=271_288_777,
                integrity="sha512-Eyx9g0Exkm1EukCL8FWOSwBVfuNxOUHBJz/hsJjizjj+oBD86utXfJ8cs9ucGoJ+vippZe3UfqFSaQS6+39RmA==",
            ), "bin/opencode"),
            "linux-arm64": (Package(
                "@opencode/cli-linux-arm64", "2.6.7", size=126_946_683, unpacked=264_752_396,
                integrity="sha512-AorHS/AjYMOe28JI/EWBVpNLf7eQSMpU8sGf8rK8SENixtiKGtYxPRGdwPvNUVtyf+5tuVgiwmmOiZdiS4K1Ug==",
            ), "bin/opencode"),
        },
        # Its settings are not read by all of what looks for another version.
        env={"OPENCODE_DISABLE_AUTOUPDATE": "1"},
        settings={"update": "disable"},
    ),
})
