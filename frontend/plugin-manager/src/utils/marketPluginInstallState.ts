import { compareVersion } from '@/utils/version'

export type EffectivePluginSource = 'builtin' | 'market' | 'manual' | 'imported' | 'unknown'

export interface MarketInstalledState {
  plugin_id: string
  effective_source?: string | null
  effective_version?: string | null
  market_installed?: boolean
  builtin_version?: string | null
  latest_market_version?: string | null
  latest_install_source?: {
    plugin_market_id?: string
    channel: 'stable' | 'beta'
    version: string
    package_sha256: string
    payload_hash: string | null
    package_url: string
    published_at: string
  } | null
}

export type MarketPluginActionKind =
  | 'install'
  | 'override_builtin'
  | 'upgrade'
  | 'installed'
  | 'builtin'
  | 'blocked'
  | 'unavailable'

export interface MarketPluginAction {
  kind: MarketPluginActionKind
  effectiveSource: EffectivePluginSource
  currentVersion: string
  targetVersion: string
  installed: boolean
}

export async function fetchInstalledProjection<T extends MarketInstalledState>(
  fetcher: () => Promise<Response | null>
): Promise<T[] | null> {
  try {
    const response = await fetcher()
    if (!response?.ok) return null
    const data = await response.json()
    // Only an explicit array is a snapshot; a malformed success response must
    // not erase the last known installed state as if every plugin was removed.
    const installed: unknown = data?.installed
    if (!Array.isArray(installed) || !installed.every((item) => (
      item !== null && typeof item === 'object'
      && typeof item.plugin_id === 'string' && item.plugin_id.trim().length > 0
    ))) return null
    return installed as T[]
  } catch {
    return null
  }
}

export function inferUnresolvedLocalConflict(
  projectionLoaded: boolean,
  installedState: MarketInstalledState | null | undefined,
  localIdentityMatch: boolean
): boolean {
  return projectionLoaded && !installedState && localIdentityMatch
}

export function normalizeEffectiveSource(
  state: MarketInstalledState | null | undefined
): EffectivePluginSource {
  if (!state) return 'unknown'
  const source = String(state.effective_source || '')
    .trim()
    .toLowerCase()
  if (source === 'builtin') return 'builtin'
  if (source === 'market') return 'market'
  if (source === 'manual') return 'manual'
  if (source === 'imported') return 'imported'
  if (source === 'unknown') return 'unknown'
  if (source === 'user') return state.market_installed ? 'market' : 'manual'
  if (state.market_installed || state.latest_install_source) return 'market'
  return 'unknown'
}

// Market replacement checks the recorded release, which may differ from plugin.toml.
export function installedMarketVersion(state: MarketInstalledState | null | undefined): string {
  const recorded = state?.latest_install_source?.version
  if (normalizeEffectiveSource(state) === 'market') {
    return typeof recorded === 'string' && recorded.trim() ? recorded : ''
  }
  return String(state?.effective_version || recorded || state?.builtin_version || '')
}

export function deriveMarketPluginAction(
  state: MarketInstalledState | null | undefined,
  catalogVersion: string,
  hasRelease: boolean,
  unresolvedLocalConflict = false
): MarketPluginAction {
  const effectiveSource = normalizeEffectiveSource(state)
  const currentVersion = installedMarketVersion(state)
  // The local bridge may only know the lock version. The catalog card is the
  // authoritative latest release when it is available.
  const targetVersion = String(catalogVersion || state?.latest_market_version || '')
  const installed = Boolean(state) || unresolvedLocalConflict || effectiveSource !== 'unknown'

  if (effectiveSource === 'manual') {
    return {
      kind: hasRelease ? 'upgrade' : 'blocked',
      effectiveSource,
      currentVersion,
      targetVersion,
      installed,
    }
  }
  if (
    effectiveSource === 'imported' ||
    (effectiveSource === 'unknown' && installed) ||
    (effectiveSource === 'market' && !currentVersion)
  ) {
    return {
      kind: 'blocked',
      effectiveSource,
      currentVersion,
      targetVersion,
      installed,
    }
  }
  if (effectiveSource === 'builtin') {
    const canUpgrade =
      hasRelease &&
      !!targetVersion &&
      (!currentVersion || compareVersion(currentVersion, targetVersion) < 0)
    return {
      kind: canUpgrade ? 'override_builtin' : 'builtin',
      effectiveSource,
      currentVersion,
      targetVersion,
      installed,
    }
  }
  if (effectiveSource === 'market') {
    const canUpgrade =
      hasRelease &&
      !!targetVersion &&
      compareVersion(currentVersion, targetVersion) < 0
    return {
      kind: canUpgrade ? 'upgrade' : 'installed',
      effectiveSource,
      currentVersion,
      targetVersion,
      installed,
    }
  }
  return {
    kind: hasRelease ? 'install' : 'unavailable',
    effectiveSource,
    currentVersion,
    targetVersion,
    installed: false,
  }
}
