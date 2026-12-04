"""The stack under test: the real main and memory servers in an isolated child process.

``provision`` and ``process`` run in the orchestrator; ``child_main`` and the
modules it loads (``isolation``, ``instrument``, ``control``) run in the child.
"""

#: Names under which the child counts its calls to this machine per port, among its totals:
#: ``<prefix><port>``. Both sides read them: the child counts, the orchestrator sums up.
LOCAL_CALLS_PREFIX = "local_calls:"
LOCAL_FAILED_PREFIX = "local_failed:"
