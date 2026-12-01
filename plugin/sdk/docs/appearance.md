# Appearance SDK v1

The host's pages discover the active appearance provider through
`/api/appearance/renderer`. The plugin owns the editor, theme library, schedule,
device effect settings and render snapshot. A provider registers its publication
with `plugin.sdk.plugin.appearance.AppearancePublisher` during SDK startup and
stops it during SDK shutdown. An available renderer is announced with HTTP 200
and the header `X-Neko-Appearance-Version: 1`. An unavailable renderer returns
HTTP 204.

The snapshot reuses the chat renderer's version 1 palette schema. It includes
light and dark variables, compiled material values and boolean device effect
settings. Background references in the snapshot use the same-origin
`/api/appearance/backgrounds/{hash}.{extension}` endpoint. The host only serves
files from the active provider's background directory.

The host binds the first provider to `neko_theme_studio` and pins the SHA-256
digests of its JavaScript and CSS. Theme and preset changes use the snapshot
protocol. A renderer code change requires a corresponding reviewed host digest
update. The host does not serve a renderer without a current lease or matching
digests. Lease renewal runs every two seconds. Explicit shutdown revokes the
lease, and a crashed worker's lease expires within ten seconds. A missing lease
returns a disabled palette, which restores native styling in open windows.

Providers own their user data under their SDK data directory. The host reads
only the current render snapshot and the background files needed to render it.

The static editor panel declares `file:download` to enable browser downloads
inside its sandbox. Large file results use bounded SDK responses and the panel
reassembles the chunks before downloading. The host uses its native appearance
until an approved provider starts.
