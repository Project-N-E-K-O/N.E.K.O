// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { hasPendingTutorialHandoff } from '../tutorialBootstrap'
import { PluginDashboardGuideRuntime, initPluginDashboardYuiGuideRuntime } from '../yui-guide-runtime'
import { HANDOFF_STORAGE_KEY, GUIDE_EVENTS } from '../../../shared-yui-guide/protocol'
import { createGuideOpener } from '../../../shared-yui-guide/opener'

const token = {
  token_version: 1, flow_id: 'guide', target_page: 'plugin_dashboard', consumed: false,
  expires_at: Date.now() + 60000,
}

describe('dashboard handoff', () => {
  afterEach(() => {
    window.dispatchEvent(new Event('pagehide'))
    localStorage.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('uses the same read-only token check before and after lazy loading', () => {
    const runtime = new PluginDashboardGuideRuntime()
    for (const [value, expected] of [
      [JSON.stringify(token), true],
      ['{', false],
      ['null', false],
      [JSON.stringify({ ...token, token_version: 2 }), false],
      [JSON.stringify({ ...token, flow_id: ' ' }), false],
      [JSON.stringify({ ...token, target_page: 'home' }), false],
      [JSON.stringify({ ...token, consumed: true }), false],
      [JSON.stringify({ ...token, expires_at: String(token.expires_at) }), false],
      [JSON.stringify({ ...token, expires_at: Date.now() }), false],
    ] as const) {
      localStorage.setItem(HANDOFF_STORAGE_KEY, value)
      expect(hasPendingTutorialHandoff()).toBe(expected)
      expect(runtime.hasPendingPluginDashboardHandoff()).toBe(expected)
      expect(localStorage.getItem(HANDOFF_STORAGE_KEY)).toBe(value)
    }
  })

  it('accepts the expected opener, binds replies to its origin and rejects stale request ids', () => {
    const opener = { closed: false, location: { origin: 'http://127.0.0.1:48911' } }
    vi.stubGlobal('opener', opener)
    const channel = createGuideOpener('', '')
    const message = { source: opener, origin: opener.location.origin }
    expect(channel.accepts({ ...message, source: {} } as MessageEvent)).toBe(false)
    expect(channel.accepts({ ...message, origin: 'https://invalid.example' } as unknown as MessageEvent)).toBe(false)
    expect(channel.accepts(message as unknown as MessageEvent)).toBe(true)
    expect(channel.targetOrigin()).toBe(opener.location.origin)
    const runtime = new PluginDashboardGuideRuntime()
    const resolve = vi.fn()
    runtime.pendingInterruptAck = { requestId: 'pending', resolve, timeoutId: null }
    for (const requestId of ['stale', 'pending']) {
      runtime.handleInterruptAckMessage({
        ...message, data: { type: GUIDE_EVENTS.PLUGIN_DASHBOARD_INTERRUPT_ACK_EVENT, requestId },
      } as unknown as MessageEvent)
    }
    expect(resolve).toHaveBeenCalledExactlyOnceWith(true)
    expect(runtime.pendingInterruptAck).toBeNull()
  })

  it('rechecks the original source on replay, drops duplicates, and unbinds on pagehide', async () => {
    const opener = { closed: false, location: { origin: 'http://127.0.0.1:48911' } }
    vi.stubGlobal('opener', opener)
    const run = vi.spyOn(PluginDashboardGuideRuntime.prototype, 'run').mockResolvedValue()
    const data = { type: GUIDE_EVENTS.PLUGIN_DASHBOARD_HANDOFF_EVENT, sessionId: 'current' }
    const message = (valid: boolean) => ({
      type: 'message', source: valid ? opener : null, origin: opener.location.origin, data,
    }) as unknown as MessageEvent
    initPluginDashboardYuiGuideRuntime([message(false), message(true), message(true)])
    await Promise.resolve()
    expect(run).toHaveBeenCalledExactlyOnceWith('current', {})
    window.dispatchEvent(new Event('pagehide'))
    initPluginDashboardYuiGuideRuntime([message(true)], { acceptOpenerMessages: false, preactivate: false })
    expect(run).toHaveBeenCalledOnce()
  })
})
