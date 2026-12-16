import { describe, expect, it } from 'vitest'
import type { MarketPlugin, MarketPluginVersion } from '@/api/market'
import {
  extractInstalledPluginId,
  parseMarketHandoffQuery,
  resolveHandoffRelease,
  withHandoffRelease,
} from './marketHandoff'

const basePlugin: MarketPlugin = {
  id: 58,
  slug: 'neko_pawpilot',
  rawId: 58,
  name: '猫爪副驾',
  description: 'desc',
  version: '0.0.2',
  author: { name: 'author' },
  download_url: 'https://github.com/owner/repo/releases/download/v0.0.2/pkg.neko-plugin',
  tags: [],
  downloads: 1,
  likes: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-02T00:00:00Z',
  latest_channel: 'stable',
  latest_package_sha256: 'a'.repeat(64),
  latest_payload_hash: null,
  latest_published_at: '2026-01-02T00:00:00Z',
  has_release: true,
}

describe('parseMarketHandoffQuery', () => {
  it('parses valid handoff parameters and keeps openMarket false unless openMarket=1', () => {
    expect(parseMarketHandoffQuery({
      marketPluginId: '58',
      marketVersion: '0.0.1',
    })).toEqual({
      openMarket: false,
      pluginId: '58',
      version: '0.0.1',
      hasHandoffParams: true,
    })

    expect(parseMarketHandoffQuery({
      openMarket: '1',
    })).toEqual({
      openMarket: true,
      pluginId: '',
      version: '',
      hasHandoffParams: true,
    })

    expect(parseMarketHandoffQuery({
      openMarket: '1',
      marketPluginId: '58',
      marketVersion: '0.0.1',
    })).toEqual({
      openMarket: true,
      pluginId: '58',
      version: '0.0.1',
      hasHandoffParams: true,
    })

    expect(parseMarketHandoffQuery({
      openMarket: 'false',
      marketPluginId: '../bad',
      marketVersion: '../1.0',
    })).toEqual({
      openMarket: false,
      pluginId: '',
      version: '',
      hasHandoffParams: true,
    })
  })
})

it('distinguishes a missing version from malformed or repeated versions', () => {
  const query = { marketPluginId: '58' }
  expect(parseMarketHandoffQuery(query)).toMatchObject({ pluginId: '58', version: '' })
  for (const marketVersion of ['', null, '../1', ' 1.0', '1.0 ', '1'.repeat(65), ['1', '2']]) {
    expect(parseMarketHandoffQuery({ ...query, openMarket: '1', marketVersion })).toEqual({
      openMarket: false, pluginId: '', version: '', hasHandoffParams: true,
    })
  }
})

describe('extractInstalledPluginId', () => {
  it('prefers install.plugin_id, then unpack.plugin_id, then top-level plugin_id', () => {
    expect(extractInstalledPluginId({
      install: { plugin_id: ' pawpilot ' },
      unpack: { plugin_id: 'fallback-unpack' },
      plugin_id: 'fallback-top',
    })).toBe('pawpilot')
    expect(extractInstalledPluginId({
      unpack: { plugin_id: 'from-unpack' },
      plugin_id: 'fallback-top',
    })).toBe('from-unpack')
    expect(extractInstalledPluginId({ plugin_id: 'top-only' })).toBe('top-only')
    expect(extractInstalledPluginId({ install: { plugin_id: '   ' }, plugin_id: '' })).toBeNull()
    expect(extractInstalledPluginId(null)).toBeNull()
    expect(extractInstalledPluginId('bad')).toBeNull()
  })
})

describe('resolveHandoffRelease', () => {
  it('matches requested historical version with sha256 instead of latest_version', () => {
    const versions: MarketPluginVersion[] = [
      {
        id: 2,
        plugin_id: 58,
        version: '0.0.2',
        channel: 'stable',
        package_url: basePlugin.download_url,
        package_sha256: 'a'.repeat(64),
        payload_hash: null,
        is_latest: true,
        yanked_at: null,
        yanked_reason: null,
        created_at: '2026-01-02T00:00:00Z',
      },
      {
        id: 1,
        plugin_id: 58,
        version: '0.0.1',
        channel: 'stable',
        package_url: 'https://github.com/owner/repo/releases/download/v0.0.1/pkg.neko-plugin',
        package_sha256: 'b'.repeat(64),
        payload_hash: 'c'.repeat(64),
        is_latest: false,
        yanked_at: null,
        yanked_reason: null,
        created_at: '2026-01-01T00:00:00Z',
      },
    ]

    const resolved = resolveHandoffRelease(basePlugin, versions, '0.0.1')
    expect(resolved).toEqual({
      package_url: 'https://github.com/owner/repo/releases/download/v0.0.1/pkg.neko-plugin',
      package_sha256: 'b'.repeat(64),
      payload_hash: 'c'.repeat(64),
      version: '0.0.1',
      channel: 'stable',
      published_at: '2026-01-01T00:00:00Z',
    })
    expect(withHandoffRelease(basePlugin, resolved!).version).toBe('0.0.1')
    expect(resolveHandoffRelease(basePlugin, versions, '9.9.9')).toBeNull()
  })
})
