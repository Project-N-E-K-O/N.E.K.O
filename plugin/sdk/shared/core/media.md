# Chat media

Plugins acquire and authorize their own sources. Pass bytes to the host:

```python
part = await ctx.media.upload(mp4_bytes, mime="video/mp4")
ctx.push_message(parts=[part], visibility=["chat"], ai_behavior="blind")
```

Image MIME types delegate to ctx.images.upload. Existing music and voice
interfaces are unchanged. Video parts must use the returned reference,
not an external URL or a file path. Treat references as bearer tokens.

MP4 only, up to 8 MiB, 120 seconds, 60 fps, 1920 pixels per side and
2,073,600 pixels per frame. One H.264 or VP9 track, optionally AAC.
Metadata checks are not a sandbox or a guarantee of browser codec support.
The browser plays only on demand. References expire after 15 minutes,
server restart or eviction (four clips per plugin, eight globally).
Do not rely on chat history for persistent storage.
