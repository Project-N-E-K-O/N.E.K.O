"""Where nekobox keeps its code-side assets and its run data.

Standard library only: the orchestrator process imports this before it has
decided anything about isolation, and must not pull a product module in.
"""
from __future__ import annotations

import getpass
import os
import re
import tempfile
from pathlib import Path

#: Repository root (the directory that holds ``tests/``).
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

#: Code directory, tracked by git.
CODE_DIR: Path = Path(__file__).resolve().parent

#: Run data directory. Ignored by git as a whole; holds run directories, the
#: local key file and anything else a run produces.
DATA_DIR_ENV = "NEKOBOX_DATA_DIR"


def data_dir() -> Path:
    """The run data directory, honouring ``NEKOBOX_DATA_DIR`` when it is set."""
    override = os.environ.get(DATA_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return PROJECT_ROOT / "tests" / "nekobox_data"


#: Where runs reserve their ports, when it should not be the default place.
PORT_LOCKS_ENV = "NEKOBOX_PORT_LOCKS_DIR"


def port_locks_dir() -> Path:
    """Where the runs of this machine reserve their ports: one place, whatever their data directories.

    Not below the data directory: two sandboxes with a data directory each
    would not see each other's reservations, and the ports of one whose
    application is closed for the night are free for the other to take. The
    user's temporary directory is the same for every run this user starts.

    The directory carries the user's name. Where the temporary directory is
    one for all users of the machine, a directory made by the first of them
    is not one the next can write a lock file into, and every port would
    read as taken to that user. Users of one machine do not see each other's
    reservations; they give their runs different port bases.
    """
    override = os.environ.get(PORT_LOCKS_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no name to be had: the user's number, or one name for all
        user = str(os.getuid()) if hasattr(os, "getuid") else "user"
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", user) or "user"
    return Path(tempfile.gettempdir()) / f"nekobox_port_locks_{user}"


def runs_dir() -> Path:
    """Parent of the per-run directories (one isolated data root each)."""
    return data_dir() / "runs"


#: Local, never committed: API keys for the simulated user and the judge.
KEYS_FILE_NAME = "nekobox_keys.local.json"
KEYS_FILE_ENV = "NEKOBOX_KEYS_FILE"


def keys_file() -> Path:
    """The local key file, honouring ``NEKOBOX_KEYS_FILE`` when it is set."""
    override = os.environ.get(KEYS_FILE_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return data_dir() / KEYS_FILE_NAME


#: Scoring schemas shipped with the code (phase 3 material).
BUILTIN_SCHEMAS_DIR: Path = CODE_DIR / "judge" / "scoring_schemas"


def user_schemas_dir() -> Path:
    """Scoring schemas a developer adds locally, next to the run data."""
    return data_dir() / "scoring_schemas"


#: Fixed data files of the simulated user (persona cards, life calendars).
SIMUSER_DATA_DIR: Path = CODE_DIR / "simuser" / "data"

#: Run configuration files shipped with the code.
RUN_CONFIGS_DIR: Path = CODE_DIR / "configs"

_DATA_README = """# tests/nekobox_data

nekobox（长程记忆沙箱）的本地运行数据，整个目录被 `.gitignore` 忽略，不会提交。

| 路径 | 内容 |
| --- | --- |
| `runs/<运行名>/root/` | 这次运行的隔离数据根（被测栈的 config、memory、logs 都在这里） |
| `runs/<运行名>/record/` | 这次运行的记录：对话、模型调用、后台循环触发、真值账本 |
| `nekobox_keys.local.json` | 模拟用户和裁判用的 key，只放本机 |
| `scoring_schemas/` | 本机自己加的打分表 |

可以随时删除 `runs/` 下的目录；`nekobox_keys.local.json` 删了要自己再填。
"""


def ensure_data_dirs() -> None:
    """Create the data directory and its README. Safe to call repeatedly."""
    root = data_dir()
    for directory in (root, runs_dir()):
        directory.mkdir(parents=True, exist_ok=True)
    readme = root / "README.md"
    if not readme.exists():
        readme.write_bytes(_DATA_README.encode("utf-8"))
