import { describe, expect, it } from 'vitest'

import config from './vite.config'

describe('Vite Market proxy', () => {
  it('forwards the same-origin catalog bridge during local development', () => {
    const proxy = (config as {
      server?: { proxy?: Record<string, unknown> }
    }).server?.proxy ?? {}

    expect(
      Object.keys(proxy).some((pattern) =>
        new RegExp(pattern).test('/market/catalog/api/v1/plugins')
      )
    ).toBe(true)
  })

  it('forwards the download preference endpoints during local development', () => {
    const proxy = (config as {
      server?: { proxy?: Record<string, unknown> }
    }).server?.proxy ?? {}
    const patterns = Object.keys(proxy).map((pattern) => new RegExp(pattern))

    expect(patterns.some((pattern) => pattern.test('/market/download-preferences?token=t'))).toBe(true)
    for (const path of ['/market/override-confirmation', '/market/takeover-confirmation']) {
      expect(patterns.some(pattern => pattern.test(path))).toBe(true)
      expect(patterns.some(pattern => pattern.test(path + '/other'))).toBe(false)
    }
    expect(patterns.some((pattern) => pattern.test('/market/download-history/reset?token=t'))).toBe(true)
    expect(patterns.some((pattern) => pattern.test('/market/github-proxy/measure'))).toBe(false)
  })

  it('forwards the knowledge bridge but keeps the /knowledge page on Vite', () => {
    const proxy = (config as {
      server?: { proxy?: Record<string, unknown> }
    }).server?.proxy ?? {}
    const patterns = Object.keys(proxy).map((pattern) => new RegExp(pattern))

    expect(patterns.some((pattern) => pattern.test('/market/knowledge/packs/jobs?token=t'))).toBe(true)
    expect(patterns.some((pattern) => pattern.test('/knowledge'))).toBe(false)
  })

  it('forwards the feedback bridge but keeps the author workbench route on Vite', () => {
    const proxy = (config as {
      server?: { proxy?: Record<string, unknown> }
    }).server?.proxy ?? {}
    const patterns = Object.keys(proxy).map((pattern) => new RegExp(pattern))
    const isProxied = (path: string) => patterns.some((pattern) => pattern.test(path))

    expect(isProxied('/market/feedback?kind=issue')).toBe(true)
    expect(isProxied('/market/feedback/mark-read')).toBe(true)
    expect(isProxied('/market/feedback/avatars')).toBe(true)
    expect(isProxied('/market/feedback/other')).toBe(false)
    expect(isProxied('/market/conversations/plugins/8/comments/messages')).toBe(true)
    expect(isProxied('/market/conversations/plugins/8/issues/4/messages?after_id=30')).toBe(true)
    expect(isProxied('/ui/workbench/feedback')).toBe(false)
  })

  it('forwards only the hosted document API namespace during local development', () => {
    const proxy = (config as {
      server?: { proxy?: Record<string, unknown> }
    }).server?.proxy ?? {}

    expect(proxy).toHaveProperty('/api/documents')
    expect(proxy).not.toHaveProperty('/api')
  })

  it('forwards the CSRF token bootstrap endpoint during local development', () => {
    const proxy = (config as {
      server?: { proxy?: Record<string, unknown> }
    }).server?.proxy ?? {}

    expect(
      Object.keys(proxy).some((pattern) =>
        new RegExp(pattern).test('/security/csrf-token')
      )
    ).toBe(true)
  })
})
