"""Mixed downlink load through real temporary ZMQ sockets; no services started."""
from __future__ import annotations

import asyncio
import socket
import time

import pytest

from plugin.core.zmq_transport import ChildTransport, DownlinkCapacityError, HostTransport


@pytest.mark.asyncio
async def test_slow_receiver_bulk_rpc_and_stop_have_bounded_backlog():
    host = HostTransport()
    endpoints = [host.downlink_endpoint, host.uplink_endpoint, host.message_uplink_endpoint, host.image_uplink_endpoint]
    ports = [int(endpoint.rsplit(':', 1)[1]) for endpoint in endpoints]
    tasks = []
    child = None
    try:
        # No peer is connected yet, making the actual PUSH socket back up.
        for i in range(48):
            tasks.append(asyncio.create_task(host.send_command({
                'type': 'BUS_CHANGE', 'sub_id': str(i), 'bus': 'conversations',
                'op': 'record', 'delta': {'text': 'x' * 120_000},
            })))
        for i in range(4):
            tasks.append(asyncio.create_task(host.send_response({
                'type': 'PLUGIN_TO_PLUGIN_RESPONSE', 'request_id': f'r{i}',
                'result': {'text': 'm' * 900_000}, 'error': None,
            }, bounded=True)))
        await asyncio.sleep(.1)
        pending_bytes, pending_items = host._downlink_bytes, host._downlink_items
        assert 1 <= pending_items <= 128
        assert 1_000_000 <= pending_bytes <= 8 * 1024 * 1024
        assert sum(task.done() for task in tasks) >= 1  # overload must be explicit
        started = time.monotonic()
        stop = asyncio.create_task(host.send_command({'type': 'STOP'}))
        await asyncio.sleep(.02)
        child = ChildTransport(host.downlink_endpoint, host.uplink_endpoint, host.uplink_token,
                               message_uplink_endpoint=host.message_uplink_endpoint,
                               image_uplink_endpoint=host.image_uplink_endpoint)
        first = await asyncio.wait_for(child.recv_downlink(timeout_ms=2000), timeout=3)
        await asyncio.wait_for(stop, timeout=3)
        latency = time.monotonic() - started
        assert first[1]['type'] == 'STOP'
        assert latency < 3
        # Teardown with bulk still queued must terminate waiters and return credits.
        close_started = time.monotonic()
        host.close()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=2)
        close_elapsed = time.monotonic() - close_started
        assert any(isinstance(item, DownlinkCapacityError) for item in results)
        assert host._downlink_items == host._downlink_bytes == 0
        assert close_elapsed < 2
        print(f'pending_items={pending_items} pending_bytes={pending_bytes} stop_seconds={latency:.3f} close_seconds={close_elapsed:.3f}')
    finally:
        host.close()
        if child is not None:
            child.close()
        await asyncio.gather(*tasks, return_exceptions=True)
    # Check the temporary listening endpoints have all been released.
    for port in ports:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', port))

@pytest.mark.asyncio
async def test_connected_slow_receiver_and_independent_host():
    import zmq
    import zmq.asyncio

    from plugin.core.zmq_transport import _decode_downlink, _derive_downlink_curve_keys

    slow, fast = HostTransport(), HostTransport()
    hosts = (slow, fast)
    addresses = [host.downlink_endpoint for host in hosts]
    all_endpoints = [getattr(host, attr) for host in hosts for attr in (
        'downlink_endpoint', 'uplink_endpoint', 'message_uplink_endpoint', 'image_uplink_endpoint')]
    ports = [int(endpoint.rsplit(':', 1)[1]) for endpoint in all_endpoints]
    context = zmq.asyncio.Context()
    sockets = [context.socket(zmq.PULL) for _ in addresses]
    tasks = []
    try:
        for sock, host, address in zip(sockets, hosts, addresses):
            server_pub, _server_sec, client_pub, client_sec = _derive_downlink_curve_keys(host.uplink_token)
            sock.setsockopt(zmq.LINGER, 0)
            sock.setsockopt(zmq.RCVHWM, 1)
            sock.setsockopt(zmq.CURVE_SERVERKEY, server_pub)
            sock.setsockopt(zmq.CURVE_PUBLICKEY, client_pub)
            sock.setsockopt(zmq.CURVE_SECRETKEY, client_sec)
            sock.connect(address)
        await asyncio.wait_for(asyncio.gather(
            slow.send_command({'type': 'READY'}), fast.send_command({'type': 'READY'})), 3)
        await asyncio.wait_for(asyncio.gather(*(sock.recv() for sock in sockets)), 3)
        admission_started = time.monotonic()
        for i in range(70):
            tasks.append(asyncio.create_task(slow.send_command({
                'type': 'BUS_CHANGE', 'sub_id': str(i), 'bus': 'conversations',
                'op': 'record', 'delta': {'text': 'z' * 120_000},
            })))
        for i in range(4):
            tasks.append(asyncio.create_task(slow.send_response({
                'type': 'PLUGIN_TO_PLUGIN_RESPONSE', 'request_id': f'r{i}',
                'result': {'text': 'm' * 900_000}, 'error': None,
            }, bounded=True)))
        await asyncio.sleep(.15)
        admission_elapsed = time.monotonic() - admission_started
        bytes_held, items_held = slow._downlink_bytes, slow._downlink_items
        assert admission_elapsed < 2
        assert 0 < items_held <= 128 and 0 < bytes_held <= 8 * 1024 * 1024
        started = time.monotonic()
        stop = asyncio.create_task(slow.send_command({'type': 'STOP'}))
        fast_started = time.monotonic()
        await asyncio.wait_for(fast.send_command({'type': 'STOP'}), 2)
        fast_frame = _decode_downlink(
            await asyncio.wait_for(sockets[1].recv(), 2),
            expected_token=fast.uplink_token,
        )
        fast_latency = time.monotonic() - fast_started
        assert fast_frame[1]['type'] == 'STOP'
        ahead = 0
        while True:
            frame = _decode_downlink(
                await asyncio.wait_for(sockets[0].recv(), 3),
                expected_token=slow.uplink_token,
            )
            if frame[1].get('type') == 'STOP':
                break
            ahead += 1
            assert ahead < 30
        await asyncio.wait_for(stop, 2)
        latency = time.monotonic() - started
        assert latency < 3 and fast_latency < 2
        print(f'admission_seconds={admission_elapsed:.3f} connected_pending_items={items_held} '
              f'connected_pending_bytes={bytes_held} frames_before_stop={ahead} '
              f'slow_stop_seconds={latency:.3f} fast_stop_seconds={fast_latency:.3f}')
    finally:
        slow.close()
        fast.close()
        await asyncio.gather(*tasks, return_exceptions=True)
        for sock in sockets:
            sock.close(linger=0)
        context.term()
    for port in ports:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', port))


def test_bounded_validation_cpu_on_long_text():
    from plugin.core.zmq_transport import validate_bounded_downlink
    start = time.perf_counter()
    for _ in range(70):
        validate_bounded_downlink({'text': 'x' * 120_000})
    for _ in range(4):
        validate_bounded_downlink({'text': 'm' * 900_000})
    elapsed = time.perf_counter() - start
    print(f'long_text_validation_seconds={elapsed:.6f}')
    assert elapsed < 2


@pytest.mark.asyncio
async def test_stop_that_times_out_behind_legacy_backlog_is_still_delivered():
    """The child PULL keeps its default RCVHWM, so ~1000 legacy frames fit on
    the wire and the rest wait in the host queue ahead of STOP. The STOP send
    timing out must not withdraw it: a child that catches up still gets it."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from plugin.core.communication import PluginCommunicationResourceManager

    host = HostTransport()
    child = ChildTransport(host.downlink_endpoint, host.uplink_endpoint, host.uplink_token,
                           message_uplink_endpoint=host.message_uplink_endpoint,
                           image_uplink_endpoint=host.image_uplink_endpoint)
    tasks = []
    try:
        await host.send_command({'type': 'READY'})
        assert (await asyncio.wait_for(child.recv_downlink(timeout_ms=2000), 3))[1]['type'] == 'READY'
        tasks = [asyncio.create_task(host.send_command({
            'type': 'BUS_CHANGE', 'bus': 'events', 'sub_id': str(i), 'op': 'add',
            'delta': {'text': 'l' * 500},
        })) for i in range(1500)]
        await asyncio.sleep(.3)
        assert host._downlink_priority  # the backlog reaches the host queue
        manager = SimpleNamespace(transport=host, logger=MagicMock(), plugin_id='slow')
        await PluginCommunicationResourceManager._send_stop_command_local(manager, timeout=.2)
        manager.logger.warning.assert_called_once()  # the wait itself did time out
        got_stop = False
        for _ in range(1600):
            frame = await asyncio.wait_for(child.recv_downlink(timeout_ms=2000), 3)
            if frame is None:
                break
            if frame[1].get('type') == 'STOP':
                got_stop = True
                break
        assert got_stop
    finally:
        host.close()
        child.close()
        await asyncio.gather(*tasks, return_exceptions=True)
