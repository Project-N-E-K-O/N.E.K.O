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

"""Verify that plugins can read the conversation feed.

Queries the message-plane ``conversations`` store directly — the same records a
plugin reads via ``await ctx.bus.conversations.get(since_ts=...)`` — so nothing
has to be installed to check what a plugin gets and whether the timestamps hold::

    export NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT=tcp://127.0.0.1:38865
    export NEKO_MESSAGE_PLANE_RPC_TOKEN=...
    uv run python scripts/plugin_conversation_probe.py              # live query
    uv run python scripts/plugin_conversation_probe.py --follow     # live tail
    uv run python scripts/plugin_conversation_probe.py --self-test  # offline self-check

Each line: local time | turn_type | role | channel | content.

Live RPC requires an authenticated ``_auth`` token (``--token`` or
``NEKO_MESSAGE_PLANE_RPC_TOKEN``) issued for a trusted host/plugin context;
the host's in-memory HMAC secret is not exposed to external CLI processes.
For unauthenticated standalone verification without a host token, use
``--self-test``.

Endpoint resolution: ``--rpc`` > ``NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT`` >
``tcp://127.0.0.1:38865``. Credentials are transmitted only to an endpoint
explicitly configured via ``--rpc`` or ``NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT``,
never to the unconfirmed default fallback or scanned candidate ports.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import zmq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # Allow --self-test to import plugin.*.

_DEFAULT_RPC = "tcp://127.0.0.1:38865"
_DEFAULT_STORE = "conversations"


def _iso(ts: float | None) -> str:
    if not ts:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().strftime("%H:%M:%S.%f")[:-3]
    except Exception:
        return "-"


def _query(
    sock: zmq.Socket,
    op: str,
    args: dict,
    req_id: str,
    timeout_ms: int = 3000,
    *,
    auth_token: str | None = None,
) -> dict:
    req: dict = {"v": 1, "op": op, "req_id": req_id, "args": args}
    if auth_token:
        req["_auth"] = auth_token
    sock.send_json(req)
    if not sock.poll(timeout_ms, zmq.POLLIN):
        raise TimeoutError(f"{op} 超时（{timeout_ms}ms）——宿主/插件服务器没在跑？")
    return sock.recv_json()


def _pick_endpoint(explicit: str | None) -> tuple[str, bool]:
    if explicit:
        return explicit, True
    env = (os.getenv("NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT") or "").strip()
    if env:
        return env, True
    return _DEFAULT_RPC, False


def _close_sock(sock: object) -> None:
    close_fn = getattr(sock, "close", None)
    if callable(close_fn):
        close_fn(linger=0)


def _connect(endpoint: str) -> zmq.Socket:
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.DEALER)
    sock.linger = 0
    sock.connect(endpoint)
    return sock


def _scan_endpoints(ctx: zmq.Context) -> str | None:
    """Look for a candidate message-plane server in the usual port range without sending credentials."""
    for port in range(38860, 38891):
        endpoint = f"tcp://127.0.0.1:{port}"
        sock = ctx.socket(zmq.DEALER)
        sock.linger = 0
        try:
            sock.connect(endpoint)
            req: dict = {"v": 1, "op": "ping", "req_id": "scan", "args": {}}
            sock.send_json(req)
            if sock.poll(150, zmq.POLLIN):
                raw = sock.recv()
                msg = json.loads(raw.decode("utf-8"))
                if (
                    isinstance(msg, dict)
                    and msg.get("v") == 1
                    and msg.get("req_id") == "scan"
                    and isinstance(msg.get("ok"), bool)
                ):
                    return endpoint
        except Exception:
            pass
        finally:
            sock.close(linger=0)
    return None


def _record_line(item: dict) -> str:
    payload = item.get("payload") if isinstance(item, dict) else None
    if not isinstance(payload, dict):
        payload = item if isinstance(item, dict) else {}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    ts = meta.get("ts") or payload.get("timestamp")
    return " | ".join([
        _iso(ts),
        str(meta.get("turn_type") or payload.get("type") or "-"),
        str(meta.get("role") or "-"),
        str(meta.get("channel") or ("voice" if meta.get("is_voice") else "text")),
        str(payload.get("content") or "").replace("\n", " ")[:90],
    ])


def _effective_ts(item: dict) -> float:
    """Display time of a record: producer ts first, then forward time, then seq."""
    payload = item.get("payload") if isinstance(item, dict) else None
    if not isinstance(payload, dict):
        payload = item if isinstance(item, dict) else {}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    for candidate in (meta.get("ts"), payload.get("timestamp"),
                      (item or {}).get("ts"), (item or {}).get("seq")):
        try:
            if candidate is not None:
                return float(candidate)
        except (TypeError, ValueError):
            continue
    return 0.0


def _fetch_page(sock: zmq.Socket, *, store: str, limit: int,
                since_ts: float | None, until_ts: float | None,
                req_id: str, auth_token: str | None = None) -> list[dict]:
    """One bus.query page, oldest-first by the timestamp it is displayed with."""
    payload: dict = {"store": store, "topic": "all", "limit": int(limit)}
    if since_ts is not None:
        payload["since_ts"] = float(since_ts)
    if until_ts is not None:
        payload["until_ts"] = float(until_ts)
    resp = _query(sock, "bus.query", payload, req_id, auth_token=auth_token)
    if not resp.get("ok"):
        raise RuntimeError(f"bus.query rejected: {resp.get('error')}")
    items = list((resp.get("result") or {}).get("items") or [])
    items.sort(key=_effective_ts)
    return items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", default=None, help=f"插件服务器 RPC 端点（默认 {_DEFAULT_RPC}）")
    ap.add_argument("--store", default=_DEFAULT_STORE, help="要查的 store（默认 conversations）")
    ap.add_argument("--limit", type=int, default=50, help="每次拉取的条数上限")
    ap.add_argument("--since-ts", type=float, default=None, help="只看这个时间戳之后的")
    ap.add_argument("--follow", action="store_true", help="持续跟读新对话")
    ap.add_argument("--interval", type=float, default=1.0, help="跟读轮询间隔（秒）")
    ap.add_argument("--seconds", type=float, default=0.0, help="跟读时长；0=不限")
    ap.add_argument("--show-all", action="store_true", help="跟读时也打印已有的旧记录")
    ap.add_argument("--token", default=None,
                    help="消息平面 RPC 认证令牌（默认读 NEKO_MESSAGE_PLANE_RPC_TOKEN）")
    ap.add_argument("--self-test", action="store_true",
                    help="本机起一个内存总线并塞三条对话，自检脚本链路（不需要宿主）")
    args = ap.parse_args()

    if args.self_test:
        return _self_test()

    auth_token = (args.token or os.getenv("NEKO_MESSAGE_PLANE_RPC_TOKEN") or "").strip() or None
    ctx = zmq.Context.instance()
    endpoint, is_explicit = _pick_endpoint(args.rpc)
    if auth_token is not None and not is_explicit:
        print(
            "[probe] 未通过 --rpc 或 NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT 明确指定端点，"
            f"为防止向未确认的默认地址 {endpoint} 泄露凭据，不会自动发送认证令牌。"
        )
        found = _scan_endpoints(ctx)
        if not found:
            print("[probe] 38860-38890 里也没有活的插件服务器 —— 先启动宿主，或显式传入 --rpc。")
            return 2
        print(
            f"[probe] 扫描到候选端点: {found}。\n"
            f"[probe] 确认可信后请显式使用 --rpc {found} 或设置 NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT={found} 重新运行。"
        )
        return 2
    sock: object | None = _connect(endpoint)
    try:
        try:
            resp = _query(sock, "ping", {}, "ping-1", timeout_ms=1500, auth_token=auth_token)
        except Exception as exc:
            print(f"[probe] {endpoint} 连不上（{exc}）")
            _close_sock(sock)
            sock = None
            found = _scan_endpoints(ctx)
            if not found:
                print("[probe] 38860-38890 里也没有活的插件服务器 —— 先启动宿主。")
                return 2
            print(
                f"[probe] 扫描到候选端点: {found}。\n"
                "[probe] 为防止向未确认端点的端口泄露凭据，不会自动发送 --token；"
                f"确认可信后请显式使用 --rpc {found} 重新运行。"
            )
            return 2

        if not resp.get("ok"):
            err = resp.get("error")
            code = err.get("code") if isinstance(err, dict) else None
            if code == "UNAUTHORIZED":
                print(
                    f"[probe] {endpoint} 拒绝了未认证或无效的 RPC 请求（UNAUTHORIZED）。\n"
                    "[probe] 宿主消息平面已启用按进程内存 HMAC 鉴权且不向外部 CLI 导出密钥，"
                    "独立 CLI 默认无法联机查询运行中的宿主。\n"
                    "[probe] 仅在受信任宿主/插件/测试环境中已显式获得令牌时可用 --token 或 "
                    "NEKO_MESSAGE_PLANE_RPC_TOKEN；离线自检请使用 --self-test。"
                )
            else:
                print(f"[probe] {endpoint} 有响应但不是插件服务器: {resp}")
            return 2

        print(f"[probe] 端点 {endpoint}；store={args.store}")
        print("[probe] 每行：时间 | turn_type | role | channel | content")

        deadline = time.time() + args.seconds if args.seconds else None
        # Following uses the write sequence seq, not timestamps: bus.query truncates in reverse write order, while a
        # record's timestamp may precede its write time (AI replies use the first chunk's time but persist at turn end),
        # so advancing a timestamp cursor loses records during bursts.
        since_ts = args.since_ts
        seen_seq = -1
        if args.follow and not args.show_all:
            try:
                baseline = _fetch_page(
                    sock, store=args.store, limit=int(args.limit),
                    since_ts=since_ts, until_ts=None, req_id="q-baseline",
                    auth_token=auth_token,
                )
            except Exception as exc:
                print(f"[probe] 查询失败: {exc}")
                return 2
            seen_seq = max((int(item.get("seq") or 0) for item in baseline), default=-1)
            print(f"[probe] 跟读基线：写入序号 {seen_seq}（只打印之后的新记录）")
        rounds = 0
        while True:
            try:
                items = _fetch_page(
                    sock, store=args.store, limit=int(args.limit),
                    since_ts=since_ts,
                    until_ts=None, req_id=f"q-{rounds}",
                    auth_token=auth_token,
                )
            except Exception as exc:
                print(f"[probe] 查询失败: {exc}")
                return 2
            items.sort(key=_effective_ts)

            seqs = [int(item.get("seq") or 0) for item in items]
            if seqs and seen_seq >= 0 and min(seqs) > seen_seq + 1:
                print(f"[probe] 注意：两次轮询之间写入了 {min(seqs) - seen_seq - 1} 条未取到的记录"
                      f"（写入序号跳号），请调大 --limit 或缩短 --interval")
            printed = 0
            for item in items:
                if int(item.get("seq") or 0) <= seen_seq:
                    continue  # Write sequences already printed.
                print("[probe] " + _record_line(item))
                printed += 1

            if seqs:
                seen_seq = max(seen_seq, max(seqs))
            if rounds == 0 and printed == 0 and not items:
                print("[probe] （store 里还没有记录：等一次对话/一次主动搭话再看，或还没重启宿主）")
            if not args.follow:
                break
            rounds += 1
            if deadline and time.time() >= deadline:
                break
            time.sleep(max(0.2, args.interval))

        print(
            "\n[probe] 插件侧等价写法:\n"
            "    records = await self.bus.conversations.get(since_ts=last_ts, max_count=200)\n"
            "    last_ts = max((rec.timestamp for rec in records), default=last_ts)\n"
            "    for rec in sorted(records, key=lambda r: (r.metadata or {}).get('ts') or r.timestamp):\n"
            "        role = (rec.metadata or {}).get('role')      # master | cat\n"
            "        ts = (rec.metadata or {}).get('ts') or rec.timestamp\n"
        )
        return 0
    finally:
        if sock is not None:
            _close_sock(sock)


def _self_test() -> int:
    """Start an in-memory bus, seed three records, then read them back."""
    import threading

    from plugin.message_plane.rpc_auth import mint_rpc_token
    from plugin.message_plane.rpc_server import MessagePlaneRpcServer
    from plugin.message_plane.stores import build_default_store_registry

    endpoint = "tcp://127.0.0.1:38899"
    auth_secret = "probe-self-test-secret"
    auth_token = mint_rpc_token("probe", secret=auth_secret)
    registry = build_default_store_registry(maxlen=64, frames_maxlen=4)
    store = registry.get(_DEFAULT_STORE)
    assert store is not None
    now = time.time()
    # Seeded out of order on purpose: display order must follow metadata.ts.
    store.publish("all", {
        "kind": "conversation", "type": "conversation_turn",
        "source": "main_logic.core", "timestamp": now - 1.0,
        "content": "在吗", "metadata": {"role": "master", "ts": now - 1.0},
    })
    # Same index timestamp as the record above: a cursor that advanced past it
    # would skip this sibling, so the boundary query below must see both.
    store.publish("all", {
        "kind": "conversation", "type": "conversation_turn",
        "source": "main_logic.core", "timestamp": now - 1.0,
        "content": "在的", "metadata": {"role": "master", "ts": now - 1.0},
    })
    store.publish("all", {
        "kind": "conversation", "type": "conversation_turn",
        "source": "main_logic.core", "timestamp": now - 3.0,
        "content": "喵，我在的。",
        "metadata": {"role": "cat", "ts": now - 3.0, "turn_type": "proactive_reply"},
    })

    server = MessagePlaneRpcServer(
        endpoint=endpoint,
        stores=registry,
        auth_secret=auth_secret,
        max_rps=100,
    )
    thread = threading.Thread(target=server.serve_forever, name="probe-self-test", daemon=True)
    thread.start()
    print(f"[self-test] 内存总线起在 {endpoint}，塞了 2 条主人（同时间戳）+ 1 条猫娘对话")

    sock = _connect(endpoint)
    try:
        for _ in range(20):
            try:
                if _query(sock, "ping", {}, "st-ping", timeout_ms=300, auth_token=auth_token).get("ok"):
                    break
            except Exception:
                time.sleep(0.1)
        resp = _query(
            sock,
            "bus.query",
            {"store": _DEFAULT_STORE, "topic": "all", "limit": 10},
            "st-query",
            auth_token=auth_token,
        )
        if not resp.get("ok"):
            print(f"[self-test] FAIL: query rejected: {resp.get('error')}")
            return 1
        items = list((resp.get("result") or {}).get("items") or [])
        items.sort(key=_effective_ts)
        print(f"[self-test] 读回 {len(items)} 条：")
        for item in items:
            print("[self-test] " + _record_line(item))
        lines = [_record_line(item) for item in items]
        boundary = _query(
            sock,
            "bus.query",
            {
                "store": _DEFAULT_STORE,
                "topic": "all",
                "limit": 10,
                "since_ts": now - 1.0,
            },
            "st-boundary",
            auth_token=auth_token,
        )
        if not boundary.get("ok"):
            print(f"[self-test] FAIL: boundary query rejected: {boundary.get('error')}")
            return 1
        boundary_items = (boundary.get("result") or {}).get("items") or []
        ok_order = len(lines) == 3 and "cat" in lines[0]
        # since_ts is inclusive: both records sharing a timestamp must remain available so the cursor cannot skip them.
        ok_boundary = len(boundary_items) == 2
        ok = ok_order and ok_boundary
        if not ok:
            print(f"[self-test] FAIL: order={ok_order} boundary={ok_boundary} lines={lines}")
        print("[self-test]", "OK —— 顺序按 metadata.ts，since_ts 为包含语义" if ok
              else "[self-test] FAIL")
        return 0 if ok else 1
    finally:
        sock.close(linger=0)
        server.stop()
        thread.join(timeout=2.0)
        server.close()


if __name__ == "__main__":
    sys.exit(main())
