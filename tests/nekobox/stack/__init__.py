"""The stack under test: the real main and memory servers in an isolated child process.

``provision`` and ``process`` run in the orchestrator; ``child_main`` and the
modules it loads (``isolation``, ``instrument``, ``control``) run in the child.
"""
