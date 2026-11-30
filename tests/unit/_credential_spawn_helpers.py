"""Spawn targets for test_tool_registration_credential.

Kept apart from the test module: a spawned child imports this module, and it
must import nothing but the credential module (no product loggers or storage).
"""
from __future__ import annotations


def spawned_plugin_like_child(conn) -> None:
    from utils import tool_registration_credential as child_credential

    conn.send(child_credential.current())
    conn.close()


def spawned_server_child(handoff, conn) -> None:
    """Stands in for run_main_server / run_agent_server under spawn."""
    import multiprocessing

    from utils import tool_registration_credential as child_credential

    child_credential.install_from_handoff(handoff)
    installed = child_credential.current()
    inner_parent, inner_child = multiprocessing.get_context("spawn").Pipe()
    grandchild = multiprocessing.get_context("spawn").Process(
        target=spawned_plugin_like_child, args=(inner_child,),
    )
    grandchild.start()
    grandchild_value = inner_parent.recv()
    grandchild.join(30)
    conn.send((installed, grandchild_value, handoff))
    conn.close()
