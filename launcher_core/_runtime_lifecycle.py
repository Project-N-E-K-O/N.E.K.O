"""Launcher descendant tracking, graceful shutdown, owner-death guard, and single-instance helpers."""

from __future__ import annotations

import atexit
import signal
import logging
from pathlib import Path

def _process_exe(process) -> str:
    from . import runtime as _lr
    try:
        return _lr.os.path.normcase(process.exe())
    except Exception:
        return ""


def _snapshot_server_descendants(servers) -> list | None:
    """Every live descendant of the tracked servers, as ``(process, own)``.

    Taken before teardown: a server can exit while a non-daemon child (a
    plugin host) lives on, and once the server is gone its children can no
    longer be found through it. ``own`` marks N.E.K.O's own processes: direct
    children of a server running the same executable, which is what a
    multiprocessing plugin host is. Anything further down -- a program a
    plugin started, even through ``sys.executable`` -- and anything running
    another executable (an app or file manager opened for the user) is not.

    ``None`` when the tree cannot be determined -- no psutil, or a running
    server that cannot be inspected. A server that already exited is
    skipped: in multiprocessing mode that is how every migration restart
    begins (Main exits on its own first), and its orphans could not be found
    through it anyway.

    Known limit, accepted: a descendant a server starts after the latest
    periodic refresh and leaves behind as it exits is in no snapshot, so it
    does not block the restart. Treating every exited server as unknown
    instead would block every multiprocessing restart; closing the gap needs
    the server to hand over its own list as it shuts down.
    """
    from . import runtime as _lr
    try:
        import psutil
    except ImportError:
        return None
    try:
        launcher_exe = _lr._process_exe(psutil.Process())
    except psutil.Error:
        launcher_exe = ""
    own_exes = {
        launcher_exe,
        _lr.os.path.normcase(_lr.sys.executable),
        _lr.os.path.normcase(getattr(_lr.sys, "_base_executable", "") or _lr.sys.executable),
    }
    server_pids: set[int] = set()
    descendants = []
    if not any(server.get('process') for server in servers):
        # Merged mode: the servers run inside the launcher, so its plugin
        # hosts -- direct children running its own executable -- and what
        # they started are what to check. Nothing else the launcher has
        # running counts: on Windows its console host (conhost.exe) is its
        # child for as long as it lives, and would block every restart.
        try:
            launcher = psutil.Process()
            server_pids.add(launcher.pid)
            launcher_children = launcher.children()
        except (psutil.Error, OSError, ValueError):
            return None
        host_vanished = False
        for child in launcher_children:
            try:
                child_exe = _lr.os.path.normcase(child.exe())
            except psutil.NoSuchProcess:
                # Exited during the lookup: it may have been a host, and what
                # it started is out of reach now -- as for one vanishing below.
                host_vanished = True
                continue
            except (psutil.Error, OSError, ValueError):
                # Unreadable (access denied): whether it is a host cannot be
                # told, so neither can whether the result is complete.
                return None
            if child_exe not in own_exes:
                continue
            try:
                host_descendants = child.children(recursive=True)
            except psutil.NoSuchProcess:
                # This host exited mid-scan: what it started is reparented
                # and out of reach now. Keep scanning the others, but the
                # result cannot be complete.
                host_vanished = True
                continue
            except (psutil.Error, OSError, ValueError):
                return None
            descendants.append(child)
            descendants.extend(host_descendants)
        if host_vanished:
            return None
        servers = []
    for server in servers:
        proc = server.get('process')
        pid = getattr(proc, 'pid', None) if proc else None
        if not pid:
            continue
        try:
            if not proc.is_alive():
                continue
            server_process = psutil.Process(pid)
            own_exes.add(_lr._process_exe(server_process))
            server_pids.add(pid)
            descendants.extend(server_process.children(recursive=True))
        except psutil.NoSuchProcess:
            # Exited between the check and the lookup.
            continue
        except (psutil.Error, OSError, ValueError):
            return None
    own_exes.discard("")

    def _is_own(process) -> bool:
        try:
            parent_pid = process.ppid()
        except psutil.Error:
            return False
        return parent_pid in server_pids and _lr._process_exe(process) in own_exes

    return [(process, _is_own(process)) for process in descendants]


def _settle_surviving_descendants(descendants) -> bool:
    """Stop N.E.K.O's own descendants that outlived their server; True if any
    descendant is still alive.

    Only our own processes are stopped (terminate first, kill if they do not
    exit); a program opened for the user is never touched, it only keeps the
    migration restart from going ahead. ``psutil.Process`` remembers each
    process's creation time, so a recycled PID is never mistaken for one of
    these.
    """
    if not descendants:
        return False
    import psutil

    def _alive(process) -> bool:
        try:
            return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False
        except psutil.AccessDenied:
            return True

    def _signal(processes, method) -> None:
        for process in processes:
            try:
                getattr(process, method)()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                # Gone already, or not ours to signal: whether it is still
                # alive is checked below either way.
                continue

    own = [process for process, is_own in descendants if is_own and _alive(process)]
    _signal(own, "terminate")
    if own:
        psutil.wait_procs(own, timeout=3)
    own = [process for process in own if _alive(process)]
    _signal(own, "kill")
    if own:
        psutil.wait_procs(own, timeout=3)

    survivors = [process for process, _is_own in descendants if _alive(process)]
    for process in survivors:
        try:
            name = process.name()
        except psutil.Error:
            name = "?"
        print(f"[Launcher] 子进程 {name}(pid {process.pid}) 仍在运行，不安排存储迁移重启", flush=True)
    return bool(survivors)


def _descendants_block_storage_restart(allow_storage_restart: bool) -> bool:
    """Whether a server descendant keeps a migration restart from going ahead.

    Only consulted for a migration restart: an ordinary exit leaves every
    descendant alone. Descendants that could not be determined block it.
    """
    from . import runtime as _lr
    if not allow_storage_restart:
        return False
    if _lr._teardown_descendants is None:
        print("[Launcher] 无法确认服务进程的子进程是否都已退出，不安排存储迁移重启", flush=True)
        return True
    return _lr._settle_surviving_descendants(_lr._teardown_descendants)


def _still_running(process) -> bool:
    """False only once the process is known to be gone."""
    import psutil

    try:
        return bool(process.is_running())
    except psutil.NoSuchProcess:
        return False
    except Exception:
        # Not inspectable right now (access denied): no proof it stopped,
        # so it stays among what the teardown checks.
        return True


def _live_server_names() -> set:
    from . import runtime as _lr
    names = set()
    for server in _lr.SERVERS:
        proc = server.get('process')
        try:
            if proc is not None and proc.is_alive():
                names.add(server.get('name'))
        except Exception:
            continue
    return names


def _refresh_running_descendants() -> None:
    """Add what the servers have running now to what was seen before.

    Earlier entries stay while their process still runs: Main shuts itself
    down for a migration while this loop sleeps, and the next snapshot can
    no longer reach the children it left behind. Exited ones are dropped
    (psutil compares creation times, so a recycled PID never matches).
    """
    from . import runtime as _lr
    live_before = _lr._live_server_names()
    try:
        snapshot = _lr._snapshot_server_descendants(_lr.SERVERS)
    except Exception:
        snapshot = None
    if snapshot is None:
        # With no tracked server process (merged mode), the scan itself was
        # rooted at the launcher: nothing can be "seen alive again" to end the
        # uncertainty, so it stays until teardown.
        _lr._uninspected_servers |= live_before or {_lr._UNTRACKED_SCAN}
        _lr._running_descendants_known = False
        return
    live_after = _lr._live_server_names()
    if _lr._uninspected_servers <= (live_before & live_after):
        # Every server a failed refresh missed was inspected alive this time.
        _lr._uninspected_servers = set()
        _lr._running_descendants_known = True
    earlier = [(process, own) for process, own in _lr._running_descendants if _lr._still_running(process)]
    _lr._running_descendants = _lr._merge_descendant_snapshots(snapshot, earlier)


def _merge_descendant_snapshots(current: list | None, earlier: list) -> list | None:
    """The teardown snapshot plus processes only an earlier snapshot still saw."""
    if current is None:
        return None
    seen = {process for process, _own in current}
    return current + [(process, own) for process, own in earlier if process not in seen]


def _take_teardown_snapshot_once() -> None:
    """Record the servers' descendants before the first teardown step.

    Called by whichever teardown starts first -- merged mode's ordered
    shutdown stops the plugin hosts before cleanup_servers runs, and a
    subprocess a host started is no longer found through it afterwards.
    """
    from . import runtime as _lr
    if _lr._teardown_snapshot_taken:
        return
    _lr._teardown_snapshot_taken = True
    try:
        current = _lr._snapshot_server_descendants(list(_lr._iter_servers_for_shutdown()))
    except Exception:
        current = None
    if not _lr._running_descendants_known:
        current = None
    _lr._teardown_descendants = _lr._merge_descendant_snapshots(current, _lr._running_descendants)


def _request_server_shutdown(server_name: str, proc, shutdown_evt, timeout: float | None = None) -> bool:
    """Set a child's shutdown event without letting that child block the launcher.

    ``multiprocessing.Event.set()`` wakes every thread sleeping in ``wait()`` and
    then waits, with no timeout, for each one to acknowledge. A group-wide signal
    (Ctrl+Break, a process manager stopping the group) reaches the children at the
    same instant as the launcher, so a child may already be finalizing its
    interpreter when we get here: its daemon ``*-shutdown-watch`` thread is still
    registered as a sleeper but will never run again, and the acknowledgement
    never comes. Called inline, ``set()`` then hangs the launcher for good, after
    every server has in fact exited.

    So ``set()`` runs on a daemon thread and this waits for it only until it
    returns, the child is gone, or the budget runs out. A thread left behind stays
    parked inside ``set()`` and dies with the launcher; nothing else here touches
    that event again. Returns True when the request was acknowledged.
    """
    from . import runtime as _lr
    if timeout is None:
        timeout = _lr.SHUTDOWN_REQUEST_ACK_SECONDS
    done = _lr.threading.Event()
    errors: list[Exception] = []

    def _set() -> None:
        # done is set in finally either way, so anything not caught here only
        # costs the error message, never the bounded wait below.
        try:
            shutdown_evt.set()
        except Exception as exc:  # reported by the caller's thread below
            errors.append(exc)
        finally:
            done.set()

    try:
        _lr.threading.Thread(target=_set, name="neko-shutdown-request", daemon=True).start()
    except RuntimeError as exc:
        _lr._teardown_print(f"[Launcher] {server_name} shutdown request could not be sent: {exc}")
        return False

    deadline = _lr.time.monotonic() + max(0.0, float(timeout))
    try:
        while not done.wait(_lr._SHUTDOWN_REQUEST_POLL_SECONDS):
            if not proc.is_alive():
                # A child that acknowledged and then exited at once looks the
                # same from here until our set() thread is scheduled again;
                # give it a moment so only a real non-answer is reported.
                done.wait(max(0.0, min(_lr._SHUTDOWN_REQUEST_EXIT_GRACE_SECONDS, deadline - _lr.time.monotonic())))
                break
            if _lr.time.monotonic() >= deadline:
                break
    except KeyboardInterrupt:
        _lr._teardown_print(f"[Launcher] {server_name} shutdown request interrupted, continuing cleanup")
        return False

    if not done.is_set():
        _lr._teardown_print(
            f"[Launcher] {server_name} did not acknowledge the shutdown request; continuing cleanup"
        )
        return False
    if errors:
        _lr._teardown_print(f"[Launcher] {server_name} shutdown request failed: {errors[0]}")
        return False
    return True


def cleanup_servers():
    """Clean up all server processes"""
    from . import runtime as _lr
    with _lr._cleanup_lock:
        if _lr._cleanup_done:
            return
        _lr._cleanup_done = True

    try:
        # Before the first teardown step, while every server still runs --
        # but inside the try, so an interruption here cannot skip teardown
        # or leave _cleanup_complete unset.
        _lr._take_teardown_snapshot_once()
        _lr._teardown_print("\n正在关闭服务器...")
        for server in _lr._iter_servers_for_shutdown():
            proc = server.get('process')
            if not proc:
                continue

            try:
                shutdown_evt = server.get('shutdown_event')
                shutdown_complete_evt = server.get('shutdown_complete_event')
                graceful_timeout = float(server.get('graceful_shutdown_timeout') or 8)

                # First request graceful child exits.
                if proc.is_alive():
                    if shutdown_evt is not None:
                        # Never inline: set() waits without a timeout for the
                        # child to acknowledge, and a child already on its way
                        # out never does.
                        _lr._request_server_shutdown(server['name'], proc, shutdown_evt)
                    if shutdown_complete_evt is not None:
                        try:
                            shutdown_complete_evt.wait(timeout=graceful_timeout)
                        except KeyboardInterrupt:
                            _lr._teardown_print(f"[Launcher] {server['name']} shutdown wait interrupted, continuing cleanup")
                        try:
                            proc.join(timeout=2)
                        except KeyboardInterrupt:
                            _lr._teardown_print(f"[Launcher] {server['name']} join interrupted, escalating shutdown")
                    else:
                        try:
                            proc.join(timeout=graceful_timeout)
                        except KeyboardInterrupt:
                            _lr._teardown_print(f"[Launcher] {server['name']} join interrupted, escalating shutdown")

                # Step 2: terminate survivors.
                if proc.is_alive():
                    proc.terminate()
                    try:
                        proc.join(timeout=5)
                    except KeyboardInterrupt:
                        _lr._teardown_print(f"[Launcher] {server['name']} terminate wait interrupted, forcing shutdown")

                # Step 3: kill survivors.
                if proc.is_alive():
                    proc.kill()
                    try:
                        proc.join(timeout=2)
                    except KeyboardInterrupt:
                        _lr._teardown_print(f"[Launcher] {server['name']} kill wait interrupted, moving on")

                # Step 4: force-kill full trees only while parents still live, avoiding PID-reuse mistakes.
                if proc.is_alive():
                    pid = proc.pid
                    if pid:
                        if _lr.sys.platform == 'win32':
                            _lr.subprocess.run(
                                ["taskkill", "/PID", str(pid), "/T", "/F"],
                                stdout=_lr.subprocess.DEVNULL,
                                stderr=_lr.subprocess.DEVNULL,
                                check=False
                            )
                        else:
                            # macOS/Linux fallback force-kills whole trees.
                            try:
                                import psutil
                                try:
                                    parent = psutil.Process(pid)
                                    for child in parent.children(recursive=True):
                                        child.kill()
                                    parent.kill()
                                except psutil.NoSuchProcess:
                                    pass
                            except ImportError:
                                try:
                                    # Best-effort pkill fallback.
                                    _lr.subprocess.run(
                                        ["pkill", "-9", "-P", str(pid)],
                                        stdout=_lr.subprocess.DEVNULL,
                                        stderr=_lr.subprocess.DEVNULL,
                                        check=False
                                    )
                                except Exception:
                                    pass

                _lr._teardown_print(f"✓ {server['name']} 已关闭")
            except Exception as e:
                _lr._teardown_print(f"✗ {server['name']} 关闭失败: {e}")

        # Do not close Job handles here: KILL_ON_JOB_CLOSE includes the launcher itself,
        # so closing the final handle terminates this process and makes everything after cleanup_servers
        # (storage restart scheduling, single-instance unlock, exit code) dead code. The kernel closes
        # handles on process exit, exactly when whole-Job termination is desired.
    finally:
        _lr._cleanup_complete.set()


def _safe_getppid_for_owner_check() -> int:
    from . import runtime as _lr
    try:
        return int(_lr.os.getppid())
    except Exception:
        return 0


def _handle_termination_signal(signum, _frame):
    """Handle termination signals, doing our best to ensure cleanup logic runs."""
    from . import runtime as _lr
    # Owner-death cleanup is running; this TERM is our own group cleanup signaling us.
    # Exiting now stops TERM ->grace ->group KILL at step one, releasing the grandchildren
    # it must reap. _handle_owner_death always ends with os._exit, so ignoring stop requests
    # until cleanup finishes is correct semantics, not signal swallowing.
    # Also yield once the guard has merely *fired*. Between fire() setting that
    # flag and _handle_owner_death setting _owner_death_in_progress there are a
    # few dozen bytecodes, and on Linux the pdeathsig callback runs on this very
    # thread — so a concurrent SIGTERM can land in that gap, take the ordinary
    # path, and raise SystemExit straight out of fire() before the callback runs.
    # The reverse interleaving is worse: SIGTERM arriving just *before*
    # fire() sets its flag ran the whole owner-death teardown twice, with two
    # finisher threads.
    guard = _lr._parent_death_guard
    if _lr._owner_death_in_progress or (guard is not None and guard.fired):
        return

    # Fallback: dead owner but ordinary SIGTERM rather than guard-specific signal
    # (e.g. owner uses group TERM). Owner death requires group cleanup absent from this
    # ordinary shutdown path; use nonreturning _handle_owner_death instead.
    #
    # Use this criterion only if owner is the direct parent. In handoff generations, owner
    # is a grandparent and direct parent is the previous launcher that exited as planned;
    # getppid()!=owner is normally always true, misreading every ordinary SIGTERM as owner death
    # and triggering group cleanup. Ask the guard, which knows the distinction.
    if (
        guard is not None
        and guard.parent_pid > 1
        and _lr.os.name == "posix"
        and guard.owner_is_direct_parent
        and _lr._safe_getppid_for_owner_check() != guard.parent_pid
    ):
        _lr._handle_owner_death("termination_signal_orphaned")
        return

    _lr._mark_expected_launcher_shutdown()
    print(f"\n收到终止信号 ({signum})，正在关闭...", flush=True)
    _lr.cleanup_servers()
    raise SystemExit(0)


def _teardown_print(message: str) -> None:
    """print() that cannot abort the teardown it is narrating.

    Once the owner is gone the read end of our stdout pipe went with it, so every
    print on a shutdown path is a live BrokenPipeError risk — and raising there
    skips the rest of the teardown, i.e. loses the guarantee in order to log
    about it. Used by every function reachable from owner death, not only the
    owner-death functions themselves: the first unguarded print in a callee ends
    the sequence just as effectively.
    """
    try:
        print(message, flush=True)
    except Exception:
        # Nowhere left to report this: stdout is the thing that just failed.
        pass


def _handle_owner_death(mechanism: str) -> None:
    """Tear the whole topology down when the process that owns us disappears.

    This is the guarantee that lets an owner stop building external anchors: a
    runtime that cannot outlive its owner needs no supervising shell holding its
    process group, no externally owned Job holder, and no persistent lease to
    replay after a crash, because there is never anything left to recover.
    """
    from . import runtime as _lr

    _lr._owner_death_in_progress = True
    _lr._mark_expected_launcher_shutdown()
    _lr._teardown_print(f"[Launcher] Owner process is gone ({mechanism}); shutting down runtime")
    try:
        _lr.emit_frontend_event("owner_exit", {"mechanism": mechanism})
    except Exception:
        # Frontend notification is best-effort: dead owners often leave broken stdout pipes. IPC
        # failures must not block teardown and final os._exit(0).
        pass

    # Merged mode (packaged default) hosts three servers in-process, with no child handles
    # in SERVERS, so cleanup_servers() does nothing. Drive ordered shutdown first so Main
    # finishes release/cloudsave while Memory lives, before os._exit cuts it off below.
    # Run cleanup in a separate thread: Linux pdeathsig callbacks run in main-thread signal handlers,
    # as does asyncio; waiting there prevents awaited shutdown from progressing.
    requester = _lr._merged_shutdown_request
    if requester is not None:
        try:
            requester(reason=f"owner_death:{mechanism}")
        except Exception as exc:
            _lr._teardown_print(f"[Launcher] Warning: merged shutdown request failed: {exc}")
        # Deliberately NOT a daemon thread. run_merged_servers() returns as soon
        # as the ordered shutdown completes and main() then walks to its own
        # exit; a daemon would be cut off mid-teardown, losing the group sweep
        # and the very grandchildren it exists to reap. Non-daemon makes the
        # interpreter wait for it — and it ends in os._exit(0) regardless, so
        # the wait is bounded by the merged-shutdown budget above.
    # Always on its own thread, in every mode. On Linux this function runs as a
    # signal handler on the main thread, and the stack it interrupted may be the
    # cleanup it is about to wait for — waiting in place deadlocks against
    # ourselves, permanently if the signal landed inside _cleanup_lock. Handing
    # off lets the interrupted cleanup resume and finish the ordered shutdown,
    # which is what the teardown wanted from it in the first place.
    _lr._owner_death_finisher = _lr.threading.Thread(
        target=_lr._finish_owner_death,
        args=(mechanism, requester is not None),
        name="neko-owner-death-finish",
        daemon=False,
    )
    _lr._owner_death_finisher.start()


def _finish_owner_death(mechanism: str, wait_for_merged: bool) -> None:
    """Second half of owner-death teardown: cleanup, release, group sweep, exit."""
    from . import runtime as _lr
    if wait_for_merged:
        # Bound waits; still finish on timeout. _begin_merged_shutdown's watchdog also
        # os._exit(1)s after the same budget; neither protection allows indefinite hangs.
        if not _lr._merged_shutdown_complete.wait(_lr.OWNER_DEATH_MERGED_SHUTDOWN_BUDGET):
            _lr._teardown_print(
                "[Launcher] Warning: merged shutdown did not finish within "
                f"{_lr.OWNER_DEATH_MERGED_SHUTDOWN_BUDGET}s; continuing owner-death teardown"
            )

    try:
        _lr.cleanup_servers()
        # _cleanup_done only means "started". If another thread got there first,
        # returning now would group-KILL Main 0.5s later, mid release/cloudsave.
        # Bounded, and the event is set from a finally, so the sweep and the
        # os._exit(0) below stay reachable even if cleanup raises.
        # If our own call did the work its finally already set this, so the wait
        # below is skipped. Only an in-flight cleanup owned by another thread
        # leaves it clear, and that is exactly the case worth waiting out.
        if not _lr._cleanup_complete.is_set() and not _lr._cleanup_complete.wait(
            _lr.OWNER_DEATH_MERGED_SHUTDOWN_BUDGET
        ):
            _lr._teardown_print(
                "[Launcher] Warning: in-flight cleanup did not finish within "
                f"{_lr.OWNER_DEATH_MERGED_SHUTDOWN_BUDGET}s; continuing owner-death teardown"
            )
    except Exception as exc:
        _lr._teardown_print(f"[Launcher] Warning: cleanup after owner death failed: {exc}")

    # Deliberately no explicit release here. The lock is documented as held for
    # the owning process's whole lifetime, and everything below — the group TERM,
    # the grace period, the final KILL — happens while this process is still
    # alive. Releasing first opened a window where the lock was free but this
    # generation was not yet gone. The kernel drops it when we die, which is
    # exactly the semantics this module relies on everywhere else. The record
    # left behind is harmless: owner_status() proves liveness from the lock and
    # ignores any record whose lock it can take.

    try:
        _lr.sys.stdout.flush()
        _lr.sys.stderr.flush()
    except Exception:
        # BrokenPipeError on flush after owners close pipes is normal; never interrupt exit.
        pass

    # Finally reap grandchildren missed by cleanup (plugins, MCP, Chromium...).
    #
    # State the limit accurately: this runs only when the launcher **leads its own process group**.
    # Most common topology does not: owners spawn us into their inherited group,
    # making _own_process_group_id() always None and this entire block dead. It is not POSIX's
    # equivalent of Windows Job containment (the old comment overclaimed): Windows Jobs
    # apply unconditionally; this applies only for direct terminal launches or detached owner spawns.
    #
    # Nonleader topologies rely on cleanup_servers() psutil tree-killing recorded surviving servers
    # and each server's graceful shutdown. Only descendants orphaned by an **already dead**
    # server remain exposed: the kernel reparents them to init, outside both that server's
    # descendants and our cleanup group. This is a preexisting main-branch gap (this PR only
    # changed indentation), requiring separate create_time-based descendant tracking.
    _lr._escalate_own_process_group()
    _lr.os._exit(0)


def _escalate_own_process_group() -> None:
    """TERM, a bounded grace, then a group KILL — where we lead the group.

    Only reached when this process is its own process-group leader. In the
    ordinary shape the owner spawns us into *its* group, so this does nothing:
    see the residual recorded on cleanup_servers().
    """
    from . import runtime as _lr
    if _lr._own_process_group_id() is None:
        return
    if _lr._sweep_own_process_group(signal.SIGTERM):
        _lr.time.sleep(_lr.OWNER_DEATH_GROUP_GRACE_SECONDS)
    try:
        _lr.os.killpg(_lr.os.getpid(), signal.SIGKILL)
    except OSError:
        # ESRCH/EPERM means no reapable group members; callers continue exiting.
        pass


def install_parent_death_guard():
    """Arm foreground residency and report honestly what could be armed."""
    from . import runtime as _lr

    guard = _lr.parent_guard.install(_lr._handle_owner_death)
    _lr._parent_death_guard = guard
    if guard.mechanisms:
        print(
            f"[Launcher] Foreground residency armed via {', '.join(guard.mechanisms)} "
            f"(owner pid {guard.parent_pid})",
            flush=True,
        )
    else:
        print(
            "[Launcher] Warning: no parent-death mechanism available; "
            "this runtime cannot self-clean if its owner dies",
            flush=True,
        )
    _lr.emit_frontend_event(
        "foreground_residency",
        {
            "owner_pid": guard.parent_pid,
            "mechanisms": list(guard.mechanisms),
            "guaranteed": bool(guard.mechanisms),
        },
    )
    return guard


def _single_instance_extra_fields() -> dict:
    from . import runtime as _lr
    guard = _lr._parent_death_guard
    return {
        "owner_pid": guard.parent_pid if guard is not None else 0,
        "foreground_residency": list(guard.mechanisms) if guard is not None else [],
        "launch_mode": _lr.os.environ.get("NEKO_LAUNCH_MODE", "") or "",
    }


def _acquire_single_instance_ownership() -> bool:
    """Prove uniqueness with an OS lock and publish the authoritative record.

    Returns ``True`` when this process owns the runtime. Returns ``False`` when
    a live instance already exists — in which case the loser has already told
    the frontend *which* instance to attach to, instead of leaving it to rediscover
    the answer by probing ports.
    """
    from . import runtime as _lr

    handoff = _lr.os.environ.get(_lr.RESTART_HANDOFF_ENV, "").strip().lower() in ("1", "true", "yes")
    try:
        handle = _lr.single_instance.acquire_single_instance(
            instance_id=_lr.INSTANCE_ID,
            launch_id=_lr.LAUNCH_ID,
            extra=_lr._single_instance_extra_fields(),
            retries=_lr.RESTART_HANDOFF_LOCK_RETRIES if handoff else 0,
            retry_interval=_lr.RESTART_HANDOFF_LOCK_RETRY_INTERVAL,
        )
    except OSError as exc:
        # Failure to acquire lock files does not prove another instance (read-only HOME/full disk/permissions).
        # Unknown cannot mean running and reject startup, nor absent and falsely claim uniqueness;
        # report honestly and start normally.
        print(
            f"[Launcher] Warning: single-instance lock unavailable ({exc}); "
            "starting without a uniqueness proof",
            flush=True,
        )
        _lr.emit_frontend_event(
            "single_instance",
            {"role": "unverified", "reason": str(exc)},
        )
        return True

    if handle is None:
        # The winner takes the lock a moment before it publishes, so an immediate
        # read can legitimately come back empty. Give it a bounded moment rather
        # than telling the frontend "somebody else owns this" with no idea who.
        owner = {}
        deadline = _lr.time.monotonic() + _lr.DUPLICATE_RECORD_READ_BUDGET
        while True:
            status, record = _lr.single_instance.owner_status()
            if status == _lr.single_instance.OWNER_OWNED and record:
                owner = record
                break
            if status != _lr.single_instance.OWNER_OWNED or _lr.time.monotonic() >= deadline:
                # FREE is handled below; UNKNOWN cannot be improved by waiting;
                # and a winner that never publishes must not hang us forever.
                break
            _lr.time.sleep(0.02)
        if not owner and _lr.single_instance.owner_status()[0] == _lr.single_instance.OWNER_FREE:
            # The holder let go between our failed attempt and this read — it was
            # on its way out. There is no instance to attach to, so exiting as a
            # duplicate would leave the user with nothing running. Try once more;
            # arbitration is still the kernel lock alone, and losing again falls
            # through to the duplicate branch exactly as before.
            try:
                handle = _lr.single_instance.acquire_single_instance(
                    instance_id=_lr.INSTANCE_ID,
                    launch_id=_lr.LAUNCH_ID,
                    extra=_lr._single_instance_extra_fields(),
                )
            except OSError:
                # Deliberately unlike the first acquisition, which fails open on
                # OSError. By here we already know somebody won the lock at least
                # once, so refusing to start is the safe direction rather than an
                # unclearable block.
                handle = None
            if handle is None:
                # A third launcher took it between our probe and this attempt, so
                # the empty record we are holding belongs to whoever just left.
                # Read once more; still bounded, still no arbitration by probing.
                owner = _lr.single_instance.read_owner_record() or {}

    if handle is None:
        msg = "Another N.E.K.O runtime already holds the single-instance lock"
        print(
            f"[Launcher] {msg} (pid={owner.get('pid')}, instance_id={owner.get('instance_id')})",
            flush=True,
        )
        _lr.emit_frontend_event(
            "single_instance",
            {"role": "duplicate", "owner": owner, "record_path": str(_lr.single_instance.record_path())},
        )
        # Retain existing event names so older frontends recognize another instance starting.
        _lr.emit_frontend_event("startup_in_progress", {"message": msg, "owner": owner})
        return False

    # Upgrade window. An older build resolved its lock path from XDG_RUNTIME_DIR
    # or the shared temp dir; this one resolves a stable per-user path, so a
    # runtime still holding one of those is invisible to the lock we just took.
    # Probing them can only make us refuse to start — it can never make us
    # wrongly claim uniqueness — and UNKNOWN deliberately does not block.
    legacy_status, legacy_owner = _lr.single_instance.legacy_owner_status()
    if legacy_status == _lr.single_instance.OWNER_OWNED:
        msg = "An older N.E.K.O runtime is still running from a previous state directory"
        print(f"[Launcher] {msg}", flush=True)
        handle.release()
        _lr.emit_frontend_event(
            "single_instance",
            {"role": "duplicate", "owner": legacy_owner or {}, "legacy": True},
        )
        _lr.emit_frontend_event("startup_in_progress", {"message": msg, "owner": legacy_owner or {}})
        return False

    _lr._single_instance_handle = handle
    _lr.os.environ.pop(_lr.RESTART_HANDOFF_ENV, None)
    _lr.emit_frontend_event(
        "single_instance",
        {
            "role": "owner",
            "record": handle.record(),
            "record_path": str(handle.record_file),
            "lock_path": str(handle.lock_file),
        },
    )
    return True


def _publish_ready_runtime_record(launch_mode: str) -> None:
    """Freeze the final, authoritative runtime record once services are up.

    From this point an owner needs exactly one fact — this record — to know the
    instance id, the pid, and every negotiated port. It never has to reconstruct
    them by probing the three default ports and hoping the answers agree.
    """
    from . import runtime as _lr
    _lr.publish_single_instance_state(
        state=_lr.single_instance.STATE_READY,
        launch_mode=launch_mode,
        ports={
            "MAIN_SERVER_PORT": _lr.MAIN_SERVER_PORT,
            "MEMORY_SERVER_PORT": _lr.MEMORY_SERVER_PORT,
            "TOOL_SERVER_PORT": _lr.TOOL_SERVER_PORT,
        },
    )


def publish_single_instance_state(**fields) -> None:
    """Update the authoritative runtime record, if this process owns it."""
    from . import runtime as _lr
    handle = _lr._single_instance_handle
    if handle is None or not handle.held:
        return
    try:
        handle.publish(**fields)
    except Exception as exc:
        print(f"[Launcher] Warning: failed to publish runtime record: {exc}", flush=True)


def release_single_instance_ownership() -> None:
    from . import runtime as _lr

    handle = _lr._single_instance_handle
    _lr._single_instance_handle = None
    if handle is not None:
        try:
            handle.release()
        except Exception as exc:
            print(f"[Launcher] Warning: failed to release single-instance lock: {exc}", flush=True)


def register_shutdown_hooks():
    """Register shutdown hooks to cover more exit paths."""
    from . import runtime as _lr
    atexit.register(_lr.cleanup_servers)
    try:
        signal.signal(signal.SIGTERM, _lr._handle_termination_signal)
    except Exception as exc:
        logging.getLogger(_lr.__name__).debug(
            "Failed to register SIGTERM shutdown hook: %s",
            exc,
        )
    if hasattr(signal, "SIGBREAK"):
        try:
            signal.signal(signal.SIGBREAK, _lr._handle_termination_signal)
        except Exception as exc:
            logging.getLogger(_lr.__name__).debug(
                "Failed to register SIGBREAK shutdown hook: %s",
                exc,
            )


def _should_use_merged_mode() -> bool:
    """Choose merged vs multi-process mode from env override + runtime shape."""
    from . import runtime as _lr
    merged_env = _lr.os.environ.get("NEKO_MERGED", "").strip().lower()
    if merged_env in ("1", "true", "yes"):
        return True
    if merged_env in ("0", "false", "no"):
        return False
    return _lr.IS_FROZEN


def _select_launcher_mode() -> tuple[str, str]:
    """Select topology while keeping partial existing-service reuse safe."""
    from . import runtime as _lr
    if not _lr._should_use_merged_mode():
        return "multi", "configured_multi"
    if _lr._partial_or_mixed_existing_backend or _lr._existing_neko_services:
        return "multi", "partial_existing_services"
    return "merged", "configured_merged"


def _prepare_cloudsave_runtime_for_launch() -> dict:
    """Bootstrap local cloudsave state and apply any staged snapshot before services start."""
    from . import runtime as _lr
    print("[Launcher] 初始化本地 cloudsave 基础设施...", flush=True)
    _lr.reset_config_manager_cache()
    config_manager = _lr.get_config_manager(_lr.APP_NAME, migrate=False)

    if not config_manager.ensure_local_state_directory():
        diagnostic = getattr(config_manager, "_last_local_state_directory_error", None)
        if diagnostic is not None:
            raise diagnostic
        raise OSError("failed to ensure local state directory")

    with _lr.cloud_apply_fence(
        config_manager,
        mode=_lr.ROOT_MODE_BOOTSTRAP_IMPORTING,
        reason="launcher_phase0_bootstrap",
    ):
        bootstrap_result = _lr.bootstrap_local_cloudsave_environment(config_manager)
        from main_logic.cloudsave_visit_retire import removed_characters_recorder

        import_result = _lr.get_cloudsave_manager(config_manager).import_if_needed(
            reason="launcher_phase0_prelaunch_import",
            fence_already_active=True,
            # Record imported deleted local characters as retired visit entries; main-service startup reconciliation finishes retirement.
            on_characters_removed=removed_characters_recorder(config_manager),
        )

    # Likewise, lock the entire decision/write so other threads cannot intervene.
    with _lr.root_state_transaction():
        load_root_state = getattr(config_manager, "load_root_state", None)
        current_root_state = load_root_state() if callable(load_root_state) else {"mode": _lr.ROOT_MODE_NORMAL}
        if _lr.should_write_root_mode_normal_after_startup(current_root_state):
            root_state = _lr.set_root_mode(
                config_manager,
                _lr.ROOT_MODE_NORMAL,
                current_root=str(config_manager.app_docs_dir),
                last_known_good_root=str(config_manager.app_docs_dir),
            )
        else:
            root_state = current_root_state
    root_mode = str(root_state.get("mode") or "")
    root_state_event_payload = {
        "mode": root_mode,
        "is_normal": root_mode == _lr.ROOT_MODE_NORMAL,
        "is_readonly": root_mode == _lr.ROOT_MODE_MAINTENANCE_READONLY,
    }
    import_payload_source = import_result if isinstance(import_result, dict) else {}
    sanitized_import_result = {
        "success": import_payload_source.get("success"),
        "action": str(import_payload_source.get("action") or ""),
        "requested_reason": str(import_payload_source.get("requested_reason") or ""),
    }
    event_payload = {
        "root_state": root_state_event_payload,
        "manifest_name": Path(config_manager.cloudsave_manifest_path).name,
        "manifest_exists": bool(Path(config_manager.cloudsave_manifest_path).exists()),
        "import_result": sanitized_import_result,
    }
    _lr.emit_frontend_event("cloudsave_bootstrap_ready", event_payload)
    return {
        "bootstrap_result": bootstrap_result,
        "import_result": import_result,
        "root_state": root_state,
        "event_payload": event_payload,
    }


def _is_local_state_directory_error(exc) -> bool:
    from . import runtime as _lr
    if bool(getattr(exc, "local_state_directory_error", False)):
        return True
    cause = getattr(exc, "__cause__", None)
    if cause is not None and cause is not exc:
        return _lr._is_local_state_directory_error(cause)
    context = getattr(exc, "__context__", None)
    if context is not None and context is not exc:
        return _lr._is_local_state_directory_error(context)
    return False
