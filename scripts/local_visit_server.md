# 本地 Visit Servers（开发用）

`scripts/local_visit_server.py` 是一个独立的 FastAPI 服务，按 `docs/design/visit-servers-contract.md`
实现串门客户端实际会调用的那部分 /api/visit/* 端点，让**同一台机器上的两个隔离 N.E.K.O 实例**
不依赖社区 Servers 就能完成一场本地串门（两个不同本地账号 + 本地 LiveKit）。

**仅限开发/本地使用**：账号由本地 users 表固定，没有配额/封禁/跨区检查，房间只在内存里，
不会调用 LiveKit API 删房。但它签身份票用的是生产同款 `main_logic.visit.identity.mint_ticket`，
公钥走 `/api/visit/pubkeys`，LiveKit 令牌是真正的 HS256 JWT，客户端侧走的解析、验签、hello
校验路径与线上完全相同。

## 1. 启动

需要仓库的虚拟环境（Python 3.11；`uv sync` 已装好 fastapi/uvicorn/cryptography）。

```powershell
# 仓库根目录（N.E.K.O/）下
.venv\Scripts\python.exe scripts\local_visit_server.py --data-dir D:\neko-visit-data
# 或者仓库惯例
uv run python scripts/local_visit_server.py --data-dir D:\neko-visit-data
```

只绑定 `127.0.0.1`；默认端口 **48990**。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--port` | `48990` | HTTP 端口 |
| `--data-dir` | `%USERPROFILE%\.neko_local_visit` | 密钥/账号映射/状态目录 |
| `--key-file` | `<data-dir>/visit_ed25519_key.pem` | 身份票签名私钥（不存在则生成；也接受 `visit_dev_mint.py` 能读的格式） |
| `--kid` | `local1` | 公钥 id（≤16 字符，不能是保留的 `dev`） |
| `--livekit-url` | `ws://127.0.0.1:7880` | 写进 credentials 的 LiveKit URL |
| `--livekit-api-key` / `--livekit-api-secret` | `devkey` / `secret` | 签 LiveKit JWT 的密钥，默认值就是 `livekit-server --dev` 的占位密钥 |
| `--audio-bridge` | 关 | 开启 TTS 语音旁路（credentials 带 `publish:{audio:true}`）。**同一台机器上默认不要开**：两个实例共用一个扬声器，双方页面各自还会本地播放自己的 TTS，开了会让每句台词被播两遍（对端经 LiveKit 收到再播一次）→ 听起来像回声。只有两个实例在不同机器/不同音频设备时才开 |
| `--users` | 内置两个账号 | `{token: {"id": "<uuid>", "name": "..."}}` 的 JSON 文件（见下） |
| `--print-session-config TOKEN` | — | 打印该 token 的 `social_session.json` 内容与路径，然后退出 |
| `--write-session` | 关 | 配合 `--print-session-config`，写到 `$env:NEKO_USER_DATA_DIR\social_session.json` |
| `--public-url` | `http://127.0.0.1:<port>` | `--print-session-config` 写进 `baseUrl` 的地址 |

启动时会打印 base URL、data-dir、key 文件、公钥、LiveKit URL 以及**每个用户的社区 UUID / visit_uid /
名字**；**不打印 bearer token**（自定义账号的 token 来自 `--users` 文件，内置账号用下表值）。
日志/配置初始化输出都在 stderr，stdout 只用于 `--print-session-config` 的 JSON（该命令仍会按请求输出指定
token 的 session 记录，请自行保护它的输出）。

### 默认用户

| Bearer token | 社区 UUID（`/api/users/me` 的 `user.id`） | 名字 | 用途 |
|---|---|---|---|
| `local-dev-1` | `11111111-1111-4111-8111-111111111111` | Mochi | host 实例 |
| `local-dev-2` | `22222222-2222-4222-8222-222222222222` | Mint | guest 实例 |

自己加账号（每个 token 必须映射到一个 UUID；`name` 可省略，省略或为空时显示名为 `Local user <uuid前8位>`，**不会回退成 token**）：

```json
{
  "my-host-token":  {"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "name": "Mochi"},
  "my-guest-token": {"id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "name": "Mint"}
}
```

`visit_uid` 首次使用时按 `HMAC-SHA256(server_secret, 社区 UUID)[:24]` 派生并写入
`<data-dir>/visit_accounts.json`；`server_secret` 在 `<data-dir>/server_secret.hex`。同一个 data-dir
重启后 uid/vid 规则不变；删掉 data-dir 会换 uid（房间本来就只在内存里）。

**同一个 `--data-dir` 同时只允许一个服务进程**：启动时对 `<data-dir>/.visit_server.lock` 加独占锁，第二个
进程会直接报 `data directory ... is already in use by another local visit server` 并以 2 退出；服务关闭
（FastAPI shutdown/进程退出）时释放。要让多个实例共用同一台机器，请给它们不同的 `--data-dir`，或只起一个
本地 Visit Servers。锁同时保护 `visit_seen_rooms.json` 的读改写，避免两个进程互相覆盖已登记的 `visit_id`。
只有 `visit_seen_rooms.json` **不存在**才视为首次启动；已有文件为空、JSON 损坏、结构不是 id 列表或包含无效
`visit_id` 时，启动会明确报错并以 2 退出，原文件保持不变，不会静默当成空集合覆盖。

私有文件权限：`--data-dir`（以及 `--write-session` 的 `NEKO_USER_DATA_DIR`）会先设为 `0700`。身份票私钥、
`server_secret.hex`、`visit_accounts.json`、`visit_seen_rooms.json` 与 `social_session.json` 都以 `0600`
创建（先写临时文件、确认权限后再原子替换；收紧失败就放弃替换）。`.visit_server.lock` **不是**原子替换的
文件：它以 `0600` 直接 `os.open` 创建并保持在原位，通过打开的同一个文件描述符加独占锁，关闭进程时释放；
不能把它替换成临时文件，否则 POSIX 上不同进程可能锁住不同 inode，破坏互斥。已有但权限过宽的密钥/账号文件
会先收紧到 `0600`。Windows 上
`os.chmod` 只影响只读位、不改变 ACL：默认 data-dir 位于用户 profile 下会继承每用户 ACL，若把 `--data-dir`
指到其他本机账号可访问的自定义目录，请自行用 Windows ACL 限制访问（与 `profiles.json` 的约定一致）。

## 1.1 同一台机器上的语音（避免回声）

- 每个 N.E.K.O 实例的页面都会用**自己的** TTS 播放本机角色的台词（`static/visit/voice-relay.js`：
  TTS 只在页面里播）；串门的 TTS 旁路是在此之上把同一条音频发给对端、对端页面再播一遍。
- 一台机器同时开两个实例（一个浏览器两个标签页 / 两个桌面壳窗口）时，两边共用同一个扬声器：
  若开启旁路，每句台词会被播两遍（说话实例本地播一次 + 对端实例经 LiveKit 再播一次）→ 回声；
  再加上开场白双方同时说（设计如此），听起来会很乱。
- 默认（**不加 `--audio-bridge`**）credentials 不带 `publish`，客户端**不发也不收**语音轨；
  同时签出的 LiveKit JWT 也不授予 `microphone` 发布来源（host `canPublish:false` / `canPublishSources:[]`，
  guest 只允许 `["camera"]`），不遵循开关的参与者也不能往本房发布音频。两个实例各自只播自己的本地 TTS →
  同一个扬声器上每句台词恰好播一次（两只猫各说各的、不重复）。
- 想让两台机器上的实例互相听到对方的 TTS 时，才给 `local_visit_server.py` 加 `--audio-bridge`；此时 JWT 才
  允许 host 发布 `["microphone"]`、guest 发布 `["microphone","camera"]`。
- 另外：**两侧角色建议用不同音色**（`characters.json` 的 `_reserved.voice_id`，免费线路可选
  `config/api_providers.json` 的 `free_voices`，如 `yui_cn`=YUI（中文）、`gentleMaiden`=温柔少女、
  `cuteGirl`=可爱女孩 等）。`multi_instance.py init` 会沿用源 profile 的音色，复制出来的角色默认同音色，
  需要自己区分一下。

## 2. 本地 LiveKit

```powershell
livekit-server --dev
```

`--dev` 不配 key 时默认 `devkey` / `secret`，监听 `127.0.0.1:7880`（[livekit v1.13.7 `cmd/server/main.go`](https://github.com/livekit/livekit/blob/v1.13.7/cmd/server/main.go)）。
本脚本默认值与此一致。若自定义了 key/secret，两边都要改：

```powershell
livekit-server --dev --keys "mykey: mysecret"
.venv\Scripts\python.exe scripts\local_visit_server.py --livekit-api-key mykey --livekit-api-secret mysecret
```

`--dev` 保留 LiveKit 的自动建房间行为（与生产部署模板的 `auto_create:false` 不同），空房会自动回收。

> **信任边界**：`--dev` 默认的 `devkey` / `secret` 是公开的开发凭据，任何能访问该 LiveKit 且知道这组凭据的调用方都能签出 LiveKit 实例级权限的 token，进而影响同一实例上的其他测试房间及其元数据，不限于本替身或某个 `--data-dir`。下面按 data-dir 派生的房名命名空间只隔离“由各本地替身正常签发的房间凭证”，**不是 LiveKit 的访问控制**；本服务只绑 `127.0.0.1`、只做只读 `ListRooms` 也不能限制另一个 LiveKit 监听器。请把 `livekit-server --dev` 限制在可信测试边界（单人测试机、隔离网络或容器）内，不要把 7880 暴露给不可信调用方；需要跨信任边界共享时，用 `--keys` 更换默认凭据，并让不同信任边界使用各自的 LiveKit 实例。使用默认开发凭据时启动公告会打印警告。
本脚本**不会**通过 LiveKit API 删房，所以房主取消邀请/房间到期只影响本服务签发的凭证与邀请码，
已在 LiveKit 里的客户端不会被踢。

每个 `--data-dir` 有独立的 LiveKit 房间命名空间：由该目录持久化的 `server_secret` 派生
（`HMAC-SHA256(server_secret, ...)` 的 24 位十六进制），房名是
`neko-visit-<server_secret 派生命名空间>-<visit_id>`，稳定且对同一 data-dir 的重启一致。
即使两台机器用了相同路径、又共用同一个 `livekit-server --dev`，各自的 `server_secret` 不同，
房名也不会重名。因此按第 1 节为多个本地 Visit Servers 使用不同 data-dir、却共用同一个
`livekit-server --dev` 时，一个服务签发的 LiveKit 凭据只能进入它自己的房间；即使 host 在服务 A
里选择了一个服务 B 已登记的 `visit_id`，A 签出的房名仍带 A 的命名空间，不会拿到指向 B 媒体房间的凭据。
数据目录独占锁仍只约束同一个目录，但媒体房间的跨目录隔离由这个命名空间提供，不依赖各服务各自占位
或 `visit_id` 全局唯一。

## 3. 两个 N.E.K.O 实例的环境变量

每个实例（各自独立的进程/profile）启动时设置：

```powershell
$env:NEKO_SOCIAL_BASE_URL   = "http://127.0.0.1:48990"
$env:NEKO_VISIT_DEV_LIVEKIT_URL = "ws://127.0.0.1:7880"
```

说明：

- `NEKO_SOCIAL_BASE_URL` 覆盖社区/Servers 基址（`utils/social_base.py`）；`NEKO_VISIT_DEV_LIVEKIT_URL`
  让客户端把 `ws://127.0.0.1:7880` 这个回环 host 加进 LiveKit 允许表（明文 `ws://` 只对配置的
  回环 host 放行）。
- **不用设 `NEKO_VISIT_DEV_KEYFILE`**：本服务通过 `GET /api/visit/pubkeys` 发布自己的 `kid=local1`
  公钥，客户端领凭证后会刷新公钥表，验票时用同一张表。
- `NEKO_VISIT_DEV_LIVEKIT_API_KEY/SECRET` 只是被客户端读入配置，本机后端不用它签 JWT；本地串门里
  唯一签 LiveKit JWT 的是本脚本，所以不需要给 N.E.K.O 设。
- 两个实例要彼此隔离（否则同进程/同配置会触发客户端的 self_invite 拒绝和文件互踩），按
  `docs/contributing/developer-notes.md`「Neko visit: local development loopback」一节设置：
  各自独立的 `NEKO_RUNTIME_STATE_DIR`、`NEKO_STORAGE_SELECTED_ROOT`（并令 `NEKO_STORAGE_ANCHOR_ROOT`
  同值）、`NEKO_USER_DATA_DIR`，以及各自的端口组 `NEKO_MAIN_SERVER_PORT`、`NEKO_MEMORY_SERVER_PORT`、
  `NEKO_COMMENTER_SERVER_PORT`、`NEKO_TOOL_SERVER_PORT`、`NEKO_USER_PLUGIN_SERVER_PORT`。
- 不要设 `NEKO_BEHIND_PROXY`（回环校验会拒绝）。若系统设置了 `HTTP_PROXY`，确保 `NO_PROXY` 包含
  `127.0.0.1`，否则共享的 httpx 客户端可能把本地请求交给代理。

## 4. `social_session.json` 放哪、写什么

后端读会话的实际逻辑在 `main_routers/card_drop_router.py`：

- `_social_session_path()`：设了**绝对路径**的 `NEKO_USER_DATA_DIR` 时，主路径是
  `%NEKO_USER_DATA_DIR%\social_session.json`（Electron 传的就是这个）；否则主路径 = 回退路径。
- 回退路径 `_legacy_social_session_path()` = `Path(ConfigManager().memory_dir).parent / "social_session.json"`，
  即 app data 目录下的 `social_session.json`（例如 `%LOCALAPPDATA%\N.E.K.O\social_session.json`；
  若用了 `NEKO_STORAGE_SELECTED_ROOT` 则是该根目录下的 `social_session.json`）。
- `_load_social_session()` 先读主路径，读不到带 `token` 的记录才读回退路径。**两个实例各用自己的
  `NEKO_USER_DATA_DIR`，把文件写在那里最稳**，不会碰你日常的登录会话。

`_desktop_session_snapshot()` 真正读取/校验的字段：

| 字段 | 值 | 说明 |
|---|---|---|
| `token` | `local-dev-1` 或 `local-dev-2` | 必需；被当成 bearer `access_token` |
| `access_token` | 同 `token` | 真实 session 会同时写两份，这里照写 |
| `baseUrl` | `http://127.0.0.1:48990` | 必须与 `NEKO_SOCIAL_BASE_URL` 同源；为空时回落到该环境变量 |
| `local_user_id` | 对应账号的 UUID | **必需**；`_servers_session` 要求非空，且 `/api/users/me` 返回的 `user.id` 必须等于它（fake 已按 token 对应好） |
| `auth_source` | `oauth` | 真实 OAuth 会话的值；`/api/users/me` 也返回 `oauth` |
| `schema_version` | `2` | 与当前写法一致 |

`refresh_token` / `client_id` / `auth_public_url` / `login_epoch` 可以不写：`/api/users/me` 每次都能
成功校验，不会走刷新流程。

用脚本生成/写入（`--write-session` 要求 `NEKO_USER_DATA_DIR` 是绝对路径）：

```powershell
# host 实例
$env:NEKO_USER_DATA_DIR = "D:\neko-visit-host-userdata"
.venv\Scripts\python.exe scripts\local_visit_server.py --print-session-config local-dev-1 --write-session

# guest 实例（另开一个终端/另一组环境变量）
$env:NEKO_USER_DATA_DIR = "D:\neko-visit-guest-userdata"
.venv\Scripts\python.exe scripts\local_visit_server.py --print-session-config local-dev-2 --write-session
```

不加 `--write-session` 时只打印 JSON 和 `paths.primary` / `paths.legacy`，照着写到对应路径即可。
文件是无 BOM 的 UTF-8。`paths.legacy` 只通过 `peek_app_docs_dir()` 只读探测，拿不到时输出 `null`；
这个 helper 不会构造 `ConfigManager`、不会创建/迁移日常 N.E.K.O 数据目录。

## 5. 打开串门与串门人设（用户 UI）

- **`visitEnabled`**（用户设置，默认关）：在 N.E.K.O 设置页的串门分组里打开"允许串门"开关。两个
  实例都要各自打开。发布总闸 `NEKO_VISIT_ENABLED` 默认就是开的，不用设。
- **串门人设**：`config_dir/visit_persona/<character_uid>.json` 必须存在且 `reviewed:true`，否则
  建房/出门会得到本地 409 `VISIT_PERSONA_UNREVIEWED`。UI 面板 `frontend/app-shell/src/foundation/visit-persona-panel.ts`
  （首次打开"允许串门"或建房/出门被 409 时自动弹出）里生成/修改并点"保存并确认"/"确认"。两个实例
  各自给要串门的角色确认一份人设。

## 6. 一场本地串门怎么走

1. 起 `livekit-server --dev`，起本脚本，按第 3、4 节配好两个 N.E.K.O 实例并启动。
2. host 实例：打开串门，选好角色 → 建房（本地 `POST /api/visit/rooms`）→ 领 host 凭证 →
   界面显示 10 位邀请码（`[A-Z2-7]{10}`）。
3. guest 实例：输入邀请码 → 客户端调 `GET /api/visit/invites/{code}/preview` 拿 host 名字/短码 →
   确认加入 → `POST /api/visit/credentials`（guest）绑定房间，拿到 `peer_vid`。
4. host 在 60 s 内点接待；双方 transport iframe 用各自的 `vid` 和 LiveKit JWT 进同一个
   `visit_id` 房间，走数据通道 hello 互验身份票。
5. 结束后客户端后台上传转录（`POST /api/visit/transcripts`）；本服务返回成功回执，`history` /
   `details` 也能给出空的合理结构。

## 7. 已实现端点与行为

- `GET /api/users/me`：Bearer → 预置用户；返回 `{user:{id,name,display_name,avatar_url}, auth_source:"oauth"}`，
  未知/缺失 Bearer → 401 `{"code":"unauthenticated"}`。
- `GET /api/visit/pubkeys`（公开，无需 Bearer）：`{keys:[{kid,alg:"Ed25519",pub,not_before,not_after}], revoked:[], ttl_s:86400}`；
  `not_before = now-1d`、`not_after = now+30d`，每次请求按当前时间滚动。
- `POST /api/visit/credentials`：
  - host：首次登记 `visit_id`，生成一次性 10 位邀请码（600 s）；返回 `invite_code` / `invite_expires_at`；
    同一账号重复请求是续期（同 `visit_uid`/`vid`），guest 已绑定后不再返回邀请码（符合客户端解析器）。
  - guest：必须带合法 `invite_code` 且房间未结束；绑定后返回 `peer_vid`（host 的 `vid`）；
    已绑定的 guest 重连/续期仍返回同一 `vid`/`visit_uid`。
  - 同账号自邀（guest 的 `visit_uid` == host 的 `visit_uid`）→ **403 `self_invite`**，不消耗邀请；
    本地模式请用两个不同 token。
  - 邀请码 <60 s 到期 → 410 `invite_expiring`；过期未兑换 → 403 `invite_expired`（preview 为 410）；
    已取消/已结束 → 403 `invite_invalid`（preview 404）；已绑定 guest 的续期在 40 min 硬顶后 → 410 `room_ended`。
  - 返回值：`transport:"livekit"`、`expires_at`（host `iat+3000` / guest `iat+2400`）、`vendor_expires_at`
    （`iat+600`）、`vendor.livekit{url,token,ttl_s:600}`、`identity_ticket`、`visit_uid`（24 hex）、
    `vid`（`h_`/`g_` + 24 hex）、guest 的 `peer_vid`、`cross_region:false`、
    `entitlement:{tier:"sd600", free_minutes_left_today:120, concurrent_rooms_left:2}`；
    **不带 `publish`**（客户端按 `publish.audio != true` 处理：不发也不收对端 TTS 音频，各自只播自己的本地 TTS）。
    启动时加 `--audio-bridge` 才会带 `publish:{audio:true}`（两台机器场景）。
  - 其他校验：`tier` 不是 `sd600` → 403 `tier_not_entitled`；同 `visit_id` 被另一个 host 账号占用 →
    409 `role_taken`。
- `GET /api/visit/invites/{code}/preview`：`{visit_id, host_display_name, host_short_code, cross_region:false,
  expires_at, host_visit_uid}`；只读、不消耗，guest 绑定后到邀请码过期前仍可读。
- `POST /api/visit/rooms/{visit_id}/cancel`：host 取消；房间尚未结束且没有 guest 入房证据 → 200
  `{ok:true}`，邀请码立即失效、后续 guest 兑换/续期按是否已绑定 guest 返回 403 `invite_invalid` 或 410
  `room_ended`；LiveKit 查询确认**该房 guest 的 `vid`** 在参与者中（或之前已确认过）→ 409
  `guest_joined`；查询失败 → 503 `livekit_unavailable`（不改房间）；非 host 或房间不存在/已结束 → 403
  `invite_invalid`。只领过 guest 凭证但 guest 还没进房时仍可取消；只有 host 在房间里不算 guest 入房。
  已签出的 JWT 在自身 `exp` 前仍可能进房，这是本地替身无法撤回的边界（见第 8 节）。
  入房证据来自只读 `ListRooms`（看 `num_participants`）加 `ListParticipants`（按 `identity == guest_vid`
  判断），不是 guest 是否领过凭证，也不是“房间里有任何人”。查询在 worker thread 中执行，不阻塞事件循环；
  探测返回后会用当前时钟重新检查房间是否已结束，若已被并发请求结束则拒绝且不覆盖 `ended_at`。
- `POST /api/visit/rooms/pending/cancel`：作废本账号**且**完全匹配非空 `X-Client-Id` 下尚未结束的 host
  房间，返回 `{ok:true, cancelled:N}`（0..100）；请求或房间缺少 `X-Client-Id`（首次签发允许为空的历史
  记录）都不匹配，避免清理到另一个安装。待邀请（没有 guest 凭证）不需要查询即可直接作废；已领过 guest
  凭证的房间按上面的 guest-vid 入房证据判断，guest 在房的跳过，未入房的撤销。只读查询按房间分别判定失败：
  某个房间的 `ListParticipants` 失败只把该房标为 unknown，其他可独立判定的待邀请仍会取消（`ListRooms`
  失败则所有需查询的候选都记 unknown）；unknown 房间不改动，返回 503 `livekit_unavailable`（带
  `cancelled:N` 与 `unknown:M`，可能已有部分取消），客户端视为清理失败并重试。探测返回后重新检查当前结束
  状态，跳过已被并发请求结束的房间并据此计算取消数，不重复结束。探测开始时没有 guest 的候选如果在该次
  等待期间被并发签发了 guest 凭证（原本不在查询目标里），本轮也不会取消它，而是返回 503
  `cleanup_incomplete` 让调用方用新快照重试；重试时该房已有 guest，会按 guest-vid 入房证据判断，避免把
  未进入探测目标、但 guest 已在 LiveKit 房里的房间误结束。若本范围内仍有超过 100 个可取消房间，
  本次只结束 100 个并返回 503 `cleanup_incomplete`（附 `cancelled:100`），让调用方重试而不是在旧邀请仍可
  兑换时误以为清理完成；客户端把非 2xx 视为清理失败，在建房前会重试清理，不会带着旧邀请直接开新房间。
  批量清理把所有候选房间一起交给一次 worker-thread 探测，保留决定只来自服务端查询，**不采用调用方传来的
  活动列表**，因此同一账号/安装下真正未使用的邀请不会被请求方“保留”。
- `POST /api/visit/transcripts`：校验 `visit_id`/`role` 属于当前账号；单份返回 201 `{ok:true}`（重复
  200 `{ok:true,duplicate:true}`）；分块（`part`/`parts`）每个回执都带 `accepted_parts` 与 `complete`。
- `GET /api/visit/history`：当前账号已绑定 guest 的场次列表（`items[]`，含 `role`/对端名字/短码/起止时间）。
- `GET /api/visit/details/{visit_id}`：参与者可读；返回 `transport:'livekit'`、`started_at`/`ended_at`/
  `duration_s`、`usage:null`、`lines:[]`、`uploaded:{host,guest}`、`requester_role`（空转录的合法结构）。
  没有被取消、也没有超时的场次没有明确的结束时刻，`ended_at` 取查询时刻，所以 `duration_s` 只用来核对结构，
  不代表真实串门时长。
- `POST /api/visit/reports`：参与者可提交；首发 201 `{report_id}`，同一账号同一场再来 200 `{report_id, duplicate:true}`。
- `/api/visit/direct/...` 未实现（FastAPI 默认 404）。好友定向邀请（`direct`）不在这个替身的范围内；
  host 请求带 `direct:true` 时会省略 `invite_code`（只给 `invite_expires_at`），但 guest 没有对应的
  direct 端点，请走邀请码流程。

### 身份票与 JWT 细节

- 身份票：`identity.mint_ticket(claims, key)`，`kid=local1`，claims =
  `{v:1, iss:"neko-servers", aud:"neko-visit", kid, sub:visit_uid, vid, visit_id, role, transport:"livekit",
  char_tag(请求值), display_name, iat, exp(host=iat+3000 / guest=iat+2400), jti}`；`jti` 每次签发随机 22 字符。
- `visit_uid`：`HMAC-SHA256(server_secret, 社区 UUID)` 的十六进制前 24 字符。
- `vid`：`role[0] + "_" + sha256(visit_uid + "|" + visit_id)[:24]`（与契约派生规则一致）。
- LiveKit JWT：HS256，`iss`=API key，`sub`=该侧 `vid`，`name`=该侧 `display_name`，`nbf`=now，
  `exp`=now+600。房间授权对象同时写在 `video` 和 `grants` 两个 claim 里：**LiveKit 服务端读的是 `video`**
  （见 [LiveKit Tokens & grants](https://docs.livekit.io/home/server/generating-tokens/)），`grants` 是同一对象
  的副本，用于对齐本任务描述的字段名；LiveKit 会忽略未知 claim。授权内容：
  `{room: neko-visit-<server_secret 命名空间>-<visit_id>, roomJoin: true, canPublish: true, canPublishSources: [...], canSubscribe: true, canPublishData: true}`
  （房名带由该数据目录 `server_secret` 派生的命名空间，见第 2 节；客户端直接使用 JWT 里的房名，不需要自己拼）。
  其中 `canPublishSources` 在服务端独立于客户端限制媒体来源：默认 `--audio-bridge` 关时 host 为
  `canPublish:false` / `[]`（不能发布任何媒体），guest 只有 `["camera"]`（自己的相机视频）；启用
  `--audio-bridge` 后 host 才允许 `["microphone"]`（只发 TTS 音频）、guest 为 `["microphone","camera"]`。
  两侧都不能发布屏幕共享或 host 视频。取消邀请/房间到期不会踢掉已经连进 LiveKit 房间的参与者
  （不调用 LiveKit 管理 API），见第 8 节。

## 8. 已知边界

- **房间状态仅在内存，`visit_id` 有持久占位**：重启脚本后旧房间状态和邀请码全部失效（`visit_uid`/密钥仍持久化）。
  新建 host 房间时，服务端在数据目录的 `visit_seen_rooms.json` 里记下签发过的 `visit_id`（先原子写、0600，
  写失败则返回 503 `storage_unavailable`，不创建房间/邀请），重启后若客户端再拿同一个 `visit_id` 建房会
  返回 409 `role_taken`，因此旧会话的转录/举报回执不会在重启后被映射到同 `visit_id` 的新房间；旧回执查询
  通常得到 404 `unknown_visit`。这个占位只阻止同 id 复用，不恢复旧房间、邀请码或回执。已有占位文件损坏/为空/
  结构错误时启动失败并保留原文件（见第 1 节），不会静默清空占位。
- **转录只保存回执，不保存正文**：`POST /api/visit/transcripts` 成功/分块完成后只记下 `(visit_id, role)` 的完成标记，
  `details.lines` 为空。客户端把成功回执当作服务器已接管，会清掉本地待上传文件；因此之后导出、举报或重启后
  都拿不到这场串门的转录正文（重启还会让标记和房间一起消失）。`POST /api/visit/reports` 同样只保留内存里的
  `report_id`，不保存举报原因/备注/证据引用。需要保留内容时请接真实 Servers，或在本地另存一份转录/举报数据；
  这个替身只用于驱动客户端流程。
- **不调用 LiveKit 写管理 API**：取消/到期不会 DeleteRoom，也不会踢已入房的客户端；`--dev` 的 LiveKit
  会自己回收空房。已签出的凭据在自身有效期内仍可能用于入房；本服务能撤销的是房间状态与后续兑换/续期。
  取消前只读调用 `RoomService.ListRooms` 看 `num_participants`，再对非空房间调用 `ListParticipants`
  核对参与者里是否有该房 guest 的 `vid`（只有 host 不算 guest 入房）；单房查询失败返回 503
  `livekit_unavailable` 并且不改房间；批量只把查询失败的房间保留为 unknown（不改动），其他可独立判定的
  待邀请仍会取消，响应 503 带 `cancelled`/`unknown`。没有持续监听入房事件，因此一次成功看到 guest 入房后会
  记住该房间，但若 guest 在从未被查询到的空档里进过又离开，本地替身可能仍把它当作未入房。
- **没有配额/并发/封禁/跨区/限速**。`pending/cancel` 要求请求与房间的 `X-Client-Id` 都非空且相等，
  否则不命中；它不依赖调用方传来的活动列表，按服务端只读 guest-vid 入房结果保留已入房房间；一次最多
  结束 100 个，超过时先结束 100 个并返回 503 `cleanup_incomplete`（`cancelled:100`）；查询失败则保留
  unknown 房间并返回 503 `livekit_unavailable`（已取消部分用 `cancelled` 报告）。调用方需要重试到清理
  返回 200 才算完成。这与线上 Servers 用持久 `joined_at` 拒绝单房取消（409 `guest_joined`）的判据
  仍不完全相同。
- **同一账号下 `X-Client-Id` 的归属无法独立证明**：本地替身只有两个固定账号，非空且相等的
  `X-Client-Id` 就视为同一安装；知道另一个安装 `X-Client-Id` 的同账号调用方可以取消那个安装尚未入房的
  房间。要真正隔离不同安装需要客户端携带可验证的设备凭据/签名协议，超出本地替身的范围；这里只做精确
  匹配与不信任调用方活动列表，不把 `X-Client-Id` 当作强身份认证。
- 客户端 `NEKO_SOCIAL_BASE_URL` 指向本服务后，**其它**社区功能（云存档、好友通知、OAuth 登录等）也会
  打到这个只实现了上面这些端点的服务上，会失败；只建议在专门的两个本地测试 profile 里这样设。
- 服务器只绑 `127.0.0.1`，没有鉴权隔离；不要把固定 token 的它暴露到局域网。
- **LiveKit 开发凭据是实例级权限**：`livekit-server --dev` 的默认 `devkey`/`secret` 公开，任何能访问该实例的调用方都能签出实例级 token；每 data-dir 的房名命名空间只隔离本替身正常签发的房间凭证，不是访问控制，本服务只绑 `127.0.0.1` 或只读列房也不限制别的 LiveKit 监听器。请把开发 LiveKit 限制在可信测试边界内，或更换 `--keys` 并为不同信任边界隔离实例。

