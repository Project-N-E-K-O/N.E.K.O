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

服务器推送事件（`event: groove`），内容是本机当前正在播放的音乐软件的节拍；桌宠页面用它让 Live2D 模型跟着音乐摇摆。只允许本机上本应用自己的页面连接（其他来源返回 403）。

**查询参数：** `include_self` — 内置播放器正在出声时传 `true`，桌面外壳自己的音频会话也算作音乐。每个连接按自己的参数选音源：不带这个参数的页面不会跟着外壳的声音动。

**事件数据：** `{ "mode": "music" | "idle" | "error", "app": "Spotify", "self": false, "energy": 0.8, "onset": 0.2, "punch": 0.4, "bpm": 128.0, "confidence": 0.95, "phase": 0.31 }` — `phase` 是当前这一拍内的位置（0 = 正好在拍上）。`self` 为 `true` 表示音源是桌面外壳自己的音频会话，里面既有内置播放器，也有她的语音。`error` 表示读音量表出错；只要还有页面连着，服务端每隔几秒重建一次。非 Windows 平台只发一条 `{ "mode": "unsupported" }`。

::: info
只有内置清单里的桌面音乐软件算数（网易云音乐、QQ 音乐、酷狗、酷我、Spotify、Apple Music、foobar2000 等）；浏览器、视频播放器和游戏都不算。不录音：服务端读的是 Windows 给每个音频会话提供的音量峰值表，并且只在至少有一个页面连着时才读。
:::
