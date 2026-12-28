"""asyncio's time limits survive a frozen machine in the plugin suite's process as well.

plugin/tests has a conftest of its own, which installs tests/support/stall_free_timeouts.py by
itself, and its workflow is the only one that runs these limits on Linux: CI runs tests/unit on
Windows alone. So the module's own cases are collected a second time here, against what this
conftest installed, its ``wall_clock_timeouts`` and the event loop of whichever system this is.
"""

from tests.unit.test_stall_free_timeouts import *  # noqa: F401,F403
