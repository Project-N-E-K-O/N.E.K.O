# Chat media

Plugins acquire and authorize their own sources. Pass bytes to the host:

```python
part = await ctx.media.upload(mp4_bytes, mime="video/mp4")
ctx.push_message(parts=[part], visibility=["chat"], ai_behavior="blind")
```

Image MIME types delegate to ctx.images.upload. Existing music and voice
interfaces are unchanged. Video parts must use the returned reference,
not an external URL or a file path. Treat references as bearer tokens.

For large videos, pass a seekable binary stream instead of loading all bytes:

```python
with open(local_clip, "rb") as stream:
    part = await ctx.media.upload(stream, mime="video/mp4")
ctx.push_message(parts=[part], visibility=["chat"], ai_behavior="blind")
```

Use the matching MIME type. The host validates the container and tracks:

| MIME | One video track | Optional single audio track |
| --- | --- | --- |
| video/mp4 | H.264, HEVC, VP9, AV1 | AAC, Opus |
| video/webm | VP8, VP9, AV1 | Opus, Vorbis |
| video/quicktime (MOV), video/x-m4v, video/3gpp, video/3gpp2 | H.264, HEVC, VP9, AV1 | AAC, Opus |
| video/x-matroska (MKV) | compatible MP4 or WebM pair above | must match the target container |

The 60 fps limit uses average frame rate, not nominal frame rate, so variable
frame rate video is judged by its actual average. Container timestamp rounding
may report a 60 fps source slightly high; values up to 60.5 fps are accepted.

MOV, M4V, 3GP, 3G2 and MKV inputs are remuxed locally without re-encoding.
The returned MIME identifies the playback container (MP4 or WebM).
Both input and output must fit the limits. Remuxing uses an additional
temporary file; older MOV files without an ftyp box are not accepted.
Subtitles, extra audio tracks, and unsupported codecs are rejected.

No transcoding. Up to 512 MiB, 15 minutes, 60 fps, 1920 pixels per side and
2,073,600 pixels per frame. The file must include duration information.
Metadata checks are not a sandbox or a guarantee of browser codec support.
The browser plays only on demand. References expire after one hour,
server restart or eviction (four clips per plugin, eight globally, 2 GiB cache).
Do not rely on chat history for persistent storage.
Video uses a separate acknowledged transport with 512 KiB chunks and
temporary files. One active upload per plugin, two per server, 120 seconds
per transfer, 5 seconds idle between chunks; no fallback to the JPEG lane.
Validated video enters the shared cache only after the plugin confirms receipt
of the upload result. If the caller times out before that confirmation, the
temporary result is discarded after 5 seconds and does not evict cached clips.

Host upload admission uses independent FIFO queues and rolling 60-second
windows. Images: 4 active, 8 waiting (1 s), 120 requests/plugin, 480/server.
Videos: 2 active, 4 waiting (5 s), 4 requests/plugin, 16/server.
One active slot per plugin per type. Charge once at admission, not per chunk.
Queue rejection or timeout/cancellation of the host's admission wait consumes
no quota. A plugin-side timeout or cancellation does not notify the host.
The host may still admit the upload and charge one request. An incomplete
video can hold its slot until the idle timeout (about 5 seconds).
An upload that fails after admission still counts.
Do not retry immediately after rejection. Limits are per plugin server process.
