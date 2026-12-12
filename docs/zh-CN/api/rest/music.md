# 音乐 API

**前缀：** `/api/music`

音乐搜索、播放以及歌词/媒体代理端点。这些路由以完整的内联路径声明（路由器本身没有前缀），统一归属于 `/api/music` 命名空间。

源码中恰有四个 `GET` 路由：`/proxy`、`/domains`、`/search` 和 `/play/netease/{song_id}`。这是第一方播放服务，不是无限制抓取代理：`/proxy` 只接受运行时音乐源白名单内的 HTTP(S) 目标，会重新校验每次重定向，拒绝非音频内容，并执行下述 50 MB 上限。不要向不可信客户端暴露未统一认证的主服务器端口。

## 代理

### `GET /api/music/proxy`

通用媒体代理，在从音乐源拉取音频时绕过 CORS 与 Referer 限制。仅允许音乐源域名白名单中的主机；会跟随重定向，但每一跳都会重新对白名单进行校验。

**查询参数：** `url` — 要代理的远程媒体 URL（必须为 http/https）。

- 缓存/流式的判定依据上游的 `Content-Length` 头（只探测 header、不下载 body）。
- `Content-Length` 小于 10MB 的来源会被缓冲并缓存（TTL 约 6 小时），响应携带 `X-Cache: HIT` / `MISS`。
- 大于等于 10MB——**或未提供/隐藏 `Content-Length`** 的来源以流式传输（`X-Cache: STREAM`），可边下载边播放。
- 强制 50MB 的大小上限。

::: info
失败时该端点返回 JSON 信封 `{ "success": false, "error": "..." }`，并带有相应的状态码（例如 400 无效 URL、403 域名不允许、413 文件过大、504 超时）。
:::

## 域名

### `GET /api/music/domains`

返回所有音乐源的域名列表，供前端注册到其动态白名单中（用于授权代理请求）。

**响应：**

```json
{
  "success": true,
  "domains": ["..."]
}
```

## 搜索

### `GET /api/music/search`

智能音乐分发路由，在已配置的音乐源中进行搜索。

QQ 音乐作为中文歌曲的备用音源。服务端会在返回前解析临时播放地址；版权限制或未获授权的曲目不会出现在结果中。可选地导入包含 `uin` 与 `qqmusic_key` 的 QQ 音乐 Cookie（`config/qqmusic_cookies.json`），以使用账号获准播放的曲目。

**查询参数：**

- `query` — 搜索关键词（最大长度 200）。
- `limit` — 返回结果的最大数量（1–50，默认 10）。始终至少返回 5 个候选项，便于前端做智能匹配。

**响应：** 成功时返回信封 `{ "success": true, "data": [...] }`，其中包含匹配到的曲目。当关键词为空或发生错误时，返回 `{ "success": false, "data": [], "error": "...", "message": "..." }`。

## 播放

### `GET /api/music/play/netease/{song_id}`

网易云音乐智能跳转路由。使用后端的 `MUSIC_U` cookie 解析出真实的高音质 / 鉴权直链，然后发起重定向（HTTP 307）到该地址进行播放。

**路径参数：** `song_id` — 网易云歌曲 id（仅限十进制数字）。

::: info
当 `pyncm_async` 不可用、没有 cookie 或解析失败时，该端点会降级跳转到该歌曲的公开 `music.163.com` 外链。非数字的 `song_id` 返回 `{ "success": false, "error": "invalid song_id" }`，状态码为 400。
:::

## 听歌律动

### `GET /api/music/groove/stream`

服务器推送事件（`event: groove`），内容是本机当前正在播放的音乐软件的节拍；桌宠页面用它让 Live2D、VRM、MMD 和 PNGTuber 模型跟着音乐摇摆。只允许本机上本应用自己的页面连接（其他来源返回 403）。

**查询参数：** `include_self` — 内置播放器正在出声时传 `true`，桌面外壳自己的音频会话也算作音乐。每个连接按自己的参数选音源：不带这个参数的页面不会跟着外壳的声音动。

**事件数据：** `{ "mode": "music" | "game" | "idle" | "error", "app": "Spotify", "self": false, "energy": 0.8, "onset": 0.2, "punch": 0.4, "bpm": 128.0, "confidence": 0.95, "phase": 0.31 }` — `phase` 是当前这一拍内的位置（0 = 正好在拍上）。`self` 为 `true` 表示音源是桌面外壳自己的音频会话，里面既有内置播放器，也有她的语音。`error` 表示读音量表出错；只要还有页面连着，服务端每隔几秒重建一次。非 Windows 平台只发一条 `{ "mode": "unsupported" }`。

::: info
Windows 仅在有订阅时读取各进程的音量峰值，不录音。专用音乐播放器优先于浏览器和视频播放器。Chrome、Edge、Firefox、VLC 等需要出现稳定节奏才会触发摇摆。已识别的游戏出声时优先进入 `game` 模式，停止摇摆，只对不规则的突发声做动作。音量变化只能估计音乐高潮与突发声，无法区分浏览器标签页或识别具体游戏事件。
:::

可选的 `reaction` 包含 `id`、`kind`（`notes`、`climax` 或 `impact`）和强度 `level`（1 到 3）。短时间内会重复推送同一事件，按 `id` 去重。

### `POST /api/music/groove/voice`

本地页面携带 CSRF 令牌，提交当前角色名 `character`、界面语言 `language` 和 `group`。检测到背景音后，`prepare` 使用当前角色的 TTS 合成缺少的短句，每种语言共 18 条，可能消耗语音额度。音频按音色、语言及台词缓存在应用数据目录的 `cache/ambient_voice` 下，最多保留 108 条。

播放请求还需提交 `scene`。音乐（`music`）使用 `notes`、`rise`、`climax` 三组共 10 条语音。游戏（`game`）使用 `surprise`、`impact` 两组共 8 条通用感叹词，不推断游戏结果。场景与分组不匹配时返回 422。播放只读取已缓存的 WAV 或 Ogg 音频。静音或缓存未就绪时可只显示动作和符号。

### `POST /api/music/groove/context`

本地页面携带 CSRF 令牌、当前角色名 `character` 和语言 `language`，通过 `event` 报告 `listening`、`stopped` 或 `played`。音乐开始和停止会更新同一条听歌状态。感叹音频开始播放后，页面将语音响应头 `X-Ambient-Receipt` 的值作为一次性 `receipt` 发回。服务端从回执还原场景和实际台词，通过 `read` 被动通道交给角色，不触发主动回复。

听歌时页面每 8 秒刷新一次，可选的 `includeSelf` 与监听流保持一致。服务端根据音量峰值、重拍和节拍稳定性推测速度与曲风。只有内置播放器或唯一匹配的播放器窗口连续两次提供一致的有效曲目信息时，才会附上曲目。浏览器还需要有音乐站点名称和播放标记。无法确认时省略，SSE 不传窗口标题或进程 ID。
