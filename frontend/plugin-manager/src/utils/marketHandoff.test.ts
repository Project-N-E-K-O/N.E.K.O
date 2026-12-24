import { describe, expect, it } from 'vitest'
import type { MarketPlugin, MarketPluginVersion } from '@/api/market'
import {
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
  it('parses one market ID and one exact version', () => {
    expect(parseMarketHandoffQuery({ marketPluginId: '58', marketVersion: '0.0.1' })).toEqual({
      pluginId: '58', version: '0.0.1', hasHandoffParams: true,
    })
    for (const marketPluginId of ['../bad', ['58', '59'], ' 58']) {
      expect(parseMarketHandoffQuery({ marketPluginId })).toMatchObject({ pluginId: '' })
    }
  })
})

it('distinguishes a missing version from malformed or repeated versions', () => {
  const query = { marketPluginId: '58' }
  expect(parseMarketHandoffQuery(query)).toMatchObject({ pluginId: '58', version: '' })
  for (const marketVersion of ['', null, '../1', ' 1.0', '1.0 ', '1'.repeat(65), ['1', '2']]) {
    expect(parseMarketHandoffQuery({ ...query, marketVersion })).toEqual({
      pluginId: '', version: '', hasHandoffParams: true,
    })
  }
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

    const beta = { ...versions[0]!, channel: 'beta' as const, version: '0.0.3-beta' }
    expect(resolveHandoffRelease(basePlugin, [beta], beta.version)).toBeNull()
    expect(resolveHandoffRelease({ ...basePlugin, latest_channel: 'beta' }, [], basePlugin.version)).toBeNull()
    expect(resolveHandoffRelease(basePlugin, [beta], '')).toMatchObject({ version: '0.0.3-beta', channel: 'beta' })
    expect(resolveHandoffRelease(basePlugin, [{ ...beta, yanked_at: '2026-01-02' }], '')).toBeNull()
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
