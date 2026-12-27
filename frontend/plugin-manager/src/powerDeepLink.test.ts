// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Router } from 'vue-router'
import { initPowerDeepLinkBridge, resolvePowerDeepLinkLocation } from './powerDeepLink'

describe('powerDeepLink', () => {
  const originalLocation = window.location

  beforeEach(() => {
    window.history.replaceState({}, '', '/ui/?yui_opener_origin=http%3A%2F%2F127.0.0.1%3A48911')
  })

  afterEach(() => {
    vi.restoreAllMocks()
    Object.defineProperty(window, 'opener', { configurable: true, value: null })
    if (window.location !== originalLocation) {
      Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
    }
  })

  it('validates commission and familiar deep links without tab collisions', () => {
    expect(resolvePowerDeepLinkLocation({
      page: 'commission',
      commission: 'c_8f3a12',
      tab: 'diff',
    })).toEqual({
      path: '/familiars/commissions/c_8f3a12',
      query: { tab: 'diff' },
    })

    // overview is default tab and omitted from query
    expect(resolvePowerDeepLinkLocation({
      page: 'commission',
      commission: 'c_8f3a12',
      tab: 'overview',
    })).toEqual({
      path: '/familiars/commissions/c_8f3a12',
      query: {},
    })

    // familiar route only allows FamiliarSpace tabs, ignoring commission-only tabs like diff
    expect(resolvePowerDeepLinkLocation({
      page: 'familiar',
      project: 'my-web-app',
      familiar: 'sess_01',
      tab: 'diff',
    })).toEqual({
      path: '/familiars/space',
      query: { project: 'my-web-app', familiar: 'sess_01' },
    })

    expect(resolvePowerDeepLinkLocation({
      page: 'familiar',
      project: 'my-web-app',
      familiar: 'sess_01',
      tab: 'activity',
    })).toEqual({
      path: '/familiars/space',
      query: { project: 'my-web-app', familiar: 'sess_01', tab: 'activity' },
    })

    // rejects path traversal and dot segments in commission and project
    expect(resolvePowerDeepLinkLocation({
      page: 'commission',
      commission: '../etc/passwd',
    })).toEqual({ path: '/familiars/commissions' })
    expect(resolvePowerDeepLinkLocation({
      page: 'commission',
      commission: '.',
    })).toEqual({ path: '/familiars/commissions' })
    expect(resolvePowerDeepLinkLocation({
      page: 'commission',
      commission: '..',
    })).toEqual({ path: '/familiars/commissions' })

    expect(resolvePowerDeepLinkLocation({
      page: 'familiar',
      project: '../secret',
      familiar: 'sess_01',
    })).toEqual({
      path: '/familiars/space',
      query: { familiar: 'sess_01' },
    })
  })

  it('validates plugin deep links and blocks console-internal underscore routes', () => {
    expect(resolvePowerDeepLinkLocation({
      page: 'plugin',
      plugin: 'lifekit',
    })).toEqual({
      path: '/plugins/lifekit',
    })

    expect(resolvePowerDeepLinkLocation({
      page: 'plugin',
      plugin: 'mcp_adapter',
    })).toEqual({
      path: '/plugins/mcp_adapter',
    })

    // Missing, invalid, path-traversal, dot-only, or console-internal (_*) IDs fall back to /plugins
    expect(resolvePowerDeepLinkLocation({ page: 'plugin' })).toEqual({ path: '/plugins' })
    expect(resolvePowerDeepLinkLocation({ page: 'plugin', plugin: '../etc' })).toEqual({ path: '/plugins' })
    expect(resolvePowerDeepLinkLocation({ page: 'plugin', plugin: '..' })).toEqual({ path: '/plugins' })
    expect(resolvePowerDeepLinkLocation({ page: 'plugin', plugin: '...' })).toEqual({ path: '/plugins' })
    expect(resolvePowerDeepLinkLocation({ page: 'plugin', plugin: '_forge' })).toEqual({ path: '/plugins' })
    expect(resolvePowerDeepLinkLocation({ page: 'plugin', plugin: '_privacy' })).toEqual({ path: '/plugins' })
  })

  it('goes to what was said with a familiar in the agency, and nowhere where nobody is named', () => {
    expect(resolvePowerDeepLinkLocation({ page: 'agency', familiar: 's-1.a_b' })).toEqual({ path: '/agency/s/s-1.a_b' })
    for (const familiar of [undefined, '', '..', '../etc', 'a/b']) expect(resolvePowerDeepLinkLocation({ page: 'agency', familiar })).toBeNull()
  })

  it('goes where the main page says also once another window is its opener', () => {
    const push = vi.fn().mockResolvedValue(undefined)
    const mainPage = { closed: false, postMessage: vi.fn() } as unknown as Window
    const say = (familiar: string) => window.dispatchEvent(new MessageEvent('message', {
      origin: 'http://127.0.0.1:48911', source: mainPage, data: { type: 'neko:navigate_power', ref: { page: 'agency', familiar } },
    }))
    Object.defineProperty(window, 'opener', { configurable: true, value: mainPage })
    let teardown = initPowerDeepLinkBridge({ push } as unknown as Router)
    // The console found this window by its name.
    Object.defineProperty(window, 'opener', { configurable: true, value: { closed: false, postMessage: vi.fn(), location: window.location } })
    say('s2')
    expect(push.mock.lastCall).toEqual([{ path: '/agency/s/s2' }])
    // And loaded anew since: nothing in its address, nor its opener, tells of the main page.
    teardown()
    window.history.replaceState({}, '', '/ui/agency/s/s2')
    teardown = initPowerDeepLinkBridge({ push } as unknown as Router)
    say('s3')
    expect(push.mock.lastCall).toEqual([{ path: '/agency/s/s3' }])
    teardown()
  })

  it('tells the main page that it is there when that asks for it and is its opener no more', () => {
    const mainPage = { closed: false, postMessage: vi.fn() }
    const ask = (origin: string) => window.dispatchEvent(new MessageEvent('message', { origin, source: mainPage as unknown as Window, data: { type: 'neko:restore-window' } }))
    const router = { push: vi.fn() } as unknown as Router
    // It is told by itself as this window comes to be: not once more.
    Object.defineProperty(window, 'opener', { configurable: true, value: mainPage })
    const teardown = initPowerDeepLinkBridge(router)
    mainPage.postMessage.mockClear()
    ask('http://127.0.0.1:48911')
    expect(mainPage.postMessage).not.toHaveBeenCalled()
    Object.defineProperty(window, 'opener', { configurable: true, value: { closed: false, postMessage: vi.fn() } })
    ask('https://evil.example')
    expect(mainPage.postMessage).not.toHaveBeenCalled()
    ask('http://127.0.0.1:48911')
    expect(mainPage.postMessage.mock.calls).toEqual([[{ type: 'neko:power_dashboard_ready' }, 'http://127.0.0.1:48911']])
    expect(router.push).not.toHaveBeenCalled()
    teardown()
  })

  it('announces readiness to opener and navigates only on messages of an origin it trusts', () => {
    const postMessage = vi.fn()
    const fakeOpener = { closed: false, postMessage } as unknown as Window
    Object.defineProperty(window, 'opener', { configurable: true, value: fakeOpener })

    const push = vi.fn().mockResolvedValue(undefined)
    const router = { push } as unknown as Router
    const teardown = initPowerDeepLinkBridge(router)

    expect(postMessage).toHaveBeenCalledWith(
      { type: 'neko:power_dashboard_ready' },
      'http://127.0.0.1:48911',
    )

    // Wrong origin is ignored, also from the opener
    window.dispatchEvent(new MessageEvent('message', {
      origin: 'https://evil.example',
      source: fakeOpener,
      data: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c1', tab: 'plan' } },
    }))
    expect(push).not.toHaveBeenCalled()

    // Valid source + origin switches Vue Router in place
    window.dispatchEvent(new MessageEvent('message', {
      origin: 'http://127.0.0.1:48911',
      source: fakeOpener,
      data: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_42', tab: 'plan' } },
    }))
    expect(push).toHaveBeenCalledWith({
      path: '/familiars/commissions/c_42',
      query: { tab: 'plan' },
    })

    teardown()
  })

  it('trusts IPv6 loopback [::1] opener origin from yui_opener_origin', () => {
    window.history.replaceState({}, '', '/ui/?yui_opener_origin=http%3A%2F%2F%5B%3A%3A1%5D%3A48911')
    const postMessage = vi.fn()
    const fakeOpener = { closed: false, postMessage } as unknown as Window
    Object.defineProperty(window, 'opener', { configurable: true, value: fakeOpener })

    const push = vi.fn().mockResolvedValue(undefined)
    const router = { push } as unknown as Router
    const teardown = initPowerDeepLinkBridge(router)

    expect(postMessage).toHaveBeenCalledWith(
      { type: 'neko:power_dashboard_ready' },
      'http://[::1]:48911',
    )

    window.dispatchEvent(new MessageEvent('message', {
      origin: 'http://[::1]:48911',
      source: fakeOpener,
      data: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_v6', tab: 'trace' } },
    }))
    expect(push).toHaveBeenCalledWith({
      path: '/familiars/commissions/c_v6',
      query: { tab: 'trace' },
    })
    teardown()
  })

  it('announces unloading to trusted opener on pagehide and cleans up listeners on teardown', () => {
    const postMessage = vi.fn()
    const fakeOpener = { closed: false, postMessage } as unknown as Window
    Object.defineProperty(window, 'opener', { configurable: true, value: fakeOpener })

    const router = { push: vi.fn().mockResolvedValue(undefined) } as unknown as Router
    const teardown = initPowerDeepLinkBridge(router)

    expect(postMessage).toHaveBeenCalledTimes(1)
    expect(postMessage).toHaveBeenLastCalledWith(
      { type: 'neko:power_dashboard_ready' },
      'http://127.0.0.1:48911',
    )

    window.dispatchEvent(new Event('pagehide'))
    expect(postMessage).toHaveBeenCalledTimes(2)
    expect(postMessage).toHaveBeenLastCalledWith(
      { type: 'neko:power_dashboard_unloading' },
      'http://127.0.0.1:48911',
    )

    const bfcacheRestore = new Event('pageshow')
    Object.defineProperty(bfcacheRestore, 'persisted', { value: true })
    window.dispatchEvent(bfcacheRestore)
    expect(postMessage).toHaveBeenCalledTimes(3)
    expect(postMessage).toHaveBeenLastCalledWith(
      { type: 'neko:power_dashboard_ready' },
      'http://127.0.0.1:48911',
    )

    teardown()
    window.dispatchEvent(new Event('pagehide'))
    expect(postMessage).toHaveBeenCalledTimes(3)
  })
})
