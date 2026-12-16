import type { LocationQuery } from 'vue-router'
import type { MarketPlugin, MarketPluginVersion } from '@/api/market'

export interface MarketHandoffRequest {
  pluginId: string
  version: string
  nonce: number
}

export interface ParsedMarketHandoffQuery {
  openMarket: boolean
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

function firstQueryValue(raw: unknown): string {
  if (typeof raw === 'string') return raw.trim()
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0].trim()
  return ''
}

export function isValidMarketPluginId(value: string): boolean {
  return MARKET_PLUGIN_ID_RE.test(value)
}

export function isValidMarketVersion(value: unknown): value is string {
  return typeof value === 'string' && !value.includes('..') && MARKET_VERSION_RE.test(value)
}

export function parseMarketHandoffQuery(query: LocationQuery): ParsedMarketHandoffQuery {
  const openMarketRaw = firstQueryValue(query.openMarket)
  const pluginIdRaw = firstQueryValue(query.marketPluginId)
  const versionRaw = query.marketVersion
  // Only an omitted version may select the latest release.
  if (versionRaw !== undefined && !isValidMarketVersion(versionRaw)) {
    return { openMarket: false, pluginId: '', version: '', hasHandoffParams: true }
  }

  const pluginId = isValidMarketPluginId(pluginIdRaw) ? pluginIdRaw : ''
  const version = versionRaw ?? ''
  const openMarket = openMarketRaw === '1'
  const hasHandoffParams =
    query.openMarket !== undefined ||
    query.marketPluginId !== undefined ||
    query.marketVersion !== undefined

  return { openMarket, pluginId, version, hasHandoffParams }
}

export function resolveHandoffRelease(
  plugin: MarketPlugin,
  versions: MarketPluginVersion[] | null,
  requestedVersion: string,
): ResolvedInstallPayload | null {
  if (requestedVersion) {
    const matched = versions?.find((item) => item.version === requestedVersion)
    if (matched?.package_url && matched.package_sha256) {
      return {
        package_url: matched.package_url,
        package_sha256: matched.package_sha256,
        payload_hash: matched.payload_hash ?? null,
        version: matched.version,
        channel: matched.channel || null,
        published_at: matched.created_at || plugin.latest_published_at || null,
      }
    }
    if (plugin.has_release && plugin.version === requestedVersion && plugin.download_url && plugin.latest_package_sha256) {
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

  const latest = versions?.[0]
  if (latest?.package_url && latest.package_sha256) {
    return {
      package_url: latest.package_url,
      package_sha256: latest.package_sha256,
      payload_hash: latest.payload_hash ?? null,
      version: latest.version,
      channel: latest.channel || null,
      published_at: latest.created_at || plugin.latest_published_at || null,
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

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : null
}

function recordField(value: unknown, key: string): unknown {
  if (!value || typeof value !== 'object') return undefined
  return (value as Record<string, unknown>)[key]
}

export function extractInstalledPluginId(payload: unknown): string | null {
  return (
    nonEmptyString(recordField(recordField(payload, 'install'), 'plugin_id'))
    ?? nonEmptyString(recordField(recordField(payload, 'unpack'), 'plugin_id'))
    ?? nonEmptyString(recordField(payload, 'plugin_id'))
  )
}
