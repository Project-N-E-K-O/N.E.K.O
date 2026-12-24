import type { LocationQuery } from 'vue-router'
import type { MarketPlugin, MarketPluginVersion } from '@/api/market'

export interface MarketHandoffRequest {
  pluginId: string
  version: string
  nonce: number
}

export interface ParsedMarketHandoffQuery {
  pluginId: string
  version: string
  hasHandoffParams: boolean
}

export interface ResolvedInstallPayload {
  package_url: string
  package_sha256: string | null
  payload_hash: string | null
  version: string
  channel: string | null
  published_at: string | null
}

const MARKET_PLUGIN_ID_RE = /^[1-9]\d{0,14}$/
const MARKET_VERSION_RE = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$/

export function isValidMarketPluginId(value: string): boolean {
  return MARKET_PLUGIN_ID_RE.test(value)
}

export function isValidMarketVersion(value: unknown): value is string {
  return typeof value === 'string' && !value.includes('..') && MARKET_VERSION_RE.test(value)
}

export function parseMarketHandoffQuery(query: LocationQuery): ParsedMarketHandoffQuery {
  const pluginIdRaw = typeof query.marketPluginId === 'string' ? query.marketPluginId : ''
  const versionRaw = query.marketVersion
  // Only an omitted version may select the latest release.
  if (versionRaw !== undefined && !isValidMarketVersion(versionRaw)) {
    return { pluginId: '', version: '', hasHandoffParams: true }
  }

  const pluginId = isValidMarketPluginId(pluginIdRaw) ? pluginIdRaw : ''
  const version = versionRaw ?? ''
  const hasHandoffParams =
    query.marketPluginId !== undefined ||
    query.marketVersion !== undefined

  return { pluginId, version, hasHandoffParams }
}

export function resolveHandoffRelease(
  plugin: MarketPlugin,
  versions: MarketPluginVersion[] | null,
  requestedVersion: string,
  pinnedChannel: 'stable' | 'beta' = 'stable',
): ResolvedInstallPayload | null {
  if (requestedVersion && !isValidMarketVersion(requestedVersion)) return null
  // Desktop links pin stable. A renewed confirmation pins the previously selected channel.
  const selected = requestedVersion
    ? versions?.find(item => item.version === requestedVersion)
    : versions?.[0]
  if (selected) {
    if (requestedVersion && selected.channel !== pinnedChannel) return null
    if (selected.yanked_at || !selected.package_url || !selected.package_sha256 ||
      !isValidMarketVersion(selected.version)) return null
    return {
      package_url: selected.package_url,
      package_sha256: selected.package_sha256,
      payload_hash: selected.payload_hash ?? null,
      version: selected.version,
      channel: selected.channel || null,
      published_at: selected.created_at || plugin.latest_published_at || null,
    }
  }
  if (requestedVersion && plugin.latest_channel !== pinnedChannel) return null
  if (!isValidMarketVersion(plugin.version) || (requestedVersion && plugin.version !== requestedVersion)) return null
  if (plugin.has_release && plugin.download_url && plugin.latest_package_sha256) {
    return {
      package_url: plugin.download_url,
      package_sha256: plugin.latest_package_sha256,
      payload_hash: plugin.latest_payload_hash ?? null,
      version: plugin.version,
      channel: plugin.latest_channel || null,
      published_at: plugin.latest_published_at || null,
    }
  }
  return null
}

export function withHandoffRelease(
  plugin: MarketPlugin,
  release: ResolvedInstallPayload,
): MarketPlugin {
  return {
    ...plugin,
    version: release.version,
    download_url: release.package_url,
    latest_channel: release.channel || undefined,
    latest_package_sha256: release.package_sha256 || undefined,
    latest_payload_hash: release.payload_hash ?? null,
    latest_published_at: release.published_at || undefined,
    has_release: true,
  }
}
