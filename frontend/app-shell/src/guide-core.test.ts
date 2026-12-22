import { describe, expect, it, vi } from 'vitest'
import {
  GUIDE_EVENTS, createInterruptShakeMotion, getInterruptShakePoint, trackInterruptShakeMotion,
  estimateSpeechDurationMs, narrationResumeOffsetMs, normalizeGuideLocale, playGuideSequence,
} from './entries/guide-core'
import { guideTargetCenter, measureGuideTarget, spotlightBounds } from '@neko/shared-yui-guide/geometry'
import { blockGuideInteraction, setGuideCaptureListeners } from '@neko/shared-yui-guide/interaction'

describe('shared Yui guide behavior', () => {
  it('uses the same ordered scene contract for the director and dashboard', async () => {
    const play = vi.fn(async (_scene: string, index: number, _total: number) => index !== 1)
    expect(await playGuideSequence(['start', 'stop', 'unreachable'], () => true, play)).toBe(false)
    expect(play.mock.calls).toEqual([['start', 0, 3], ['stop', 1, 3]])
    expect(await playGuideSequence(['only'], () => true, play)).toBe(true)
    expect(play).toHaveBeenLastCalledWith('only', 0, 1)
  })

  it('does not report completion when the last scene is cancelled while awaiting its host', async () => {
    let active = true
    const play = vi.fn(async () => {
      await Promise.resolve()
      active = false
      return true
    })
    expect(await playGuideSequence([1], () => active, play)).toBe(false)
    expect(await playGuideSequence([2], () => active, play)).toBe(false)
    expect(play).toHaveBeenCalledOnce()
  })

  it('keeps desktop, opener and child notifications distinct', () => {
    const events = Object.values(GUIDE_EVENTS)
    expect(events).toHaveLength(13)
    expect(new Set(events).size).toBe(events.length)
    expect(GUIDE_EVENTS.PLUGIN_DASHBOARD_SKIP_REQUEST_EVENT).toBe('neko:yui-guide:plugin-dashboard:skip-request')
    expect(GUIDE_EVENTS.DESKTOP_PLUGIN_DASHBOARD_SKIP_REQUEST_EVENT).toBe('neko:yui-guide:desktop-skip-request')
  })

  it('uses screen coordinates only when both are finite', () => {
    const event = { screenX: -150, screenY: 300, clientX: 70, clientY: 100 }
    expect(getInterruptShakePoint(event, 1)).toEqual({ x: -150, y: 300, at: 1 })
    expect(getInterruptShakePoint({ ...event, screenY: NaN }, 2)).toEqual({ x: 70, y: 100, at: 2 })
  })

  it('requires eight sustained reversals and discards tiny and outdated samples', () => {
    const shake = createInterruptShakeMotion()
    const streak = vi.fn()
    const move = (x: number, at: number) => trackInterruptShakeMotion(shake, { x, y: 0, at }, streak)
    expect(move(0, 1)).toBeNull()
    expect(move(40, 10)).toBeNull()
    for (let i = 1; i <= 8; i++) expect(move(i % 2 * 200, 1 + i * 90)).toBeNull()
    expect(streak).toHaveBeenLastCalledWith(7)
    expect(move(200, 811)).toEqual({ dx: 200, dy: 0, distance: 200 })
    expect(streak).toHaveBeenLastCalledWith(8)
    expect(move(0, 2200)).toBeNull()
    expect(streak).toHaveBeenLastCalledWith(1)
    for (const [span, distance] of [[50, 200], [90, 60]] as const) {
      const motion = createInterruptShakeMotion()
      for (let i = 0; i < 10; i++) {
        expect(trackInterruptShakeMotion(motion, { x: i % 2 * distance, y: 0, at: i * span })).toBeNull()
      }
    }
  })

  it('preserves the two speech floors and safe re-entry when interrupting a clip near its end', () => {
    expect(normalizeGuideLocale('zh-TW')).toBe('zh')
    expect(normalizeGuideLocale('pt-BR')).toBe('pt')
    expect(normalizeGuideLocale('auto')).toBe('zh')
    expect(estimateSpeechDurationMs('x', 2200)).toBe(2200)
    expect(estimateSpeechDurationMs('x', 2400)).toBe(2400)
    expect(estimateSpeechDurationMs(' '.repeat(5), 2200)).toBe(0)
    expect(estimateSpeechDurationMs('x'.repeat(200), 2400)).toBe(24000)
    expect(narrationResumeOffsetMs(100, 10000)).toBe(0)
    expect(narrationResumeOffsetMs(5000, 0)).toBe(4680)
    expect(narrationResumeOffsetMs(9800, 10000)).toBe(8600)
    expect(narrationResumeOffsetMs(800, 1300)).toBe(0)
    expect(narrationResumeOffsetMs(NaN, 10000)).toBe(0)
  })

  it('keeps virtual screen positions fractional but rounds SVG masks out and clips them to the viewport', () => {
    const rect = { left: -20.25, top: 6.5, width: 50, height: 40 }
    expect(guideTargetCenter(rect)).toEqual({ x: 4.75, y: 26.5 })
    expect(spotlightBounds(rect, 8)).toEqual({ left: -28.25, top: -1.5, width: 66, height: 56 })
    expect(spotlightBounds(rect, 6, { width: 100, height: 48 })).toEqual({ left: 0, top: 0, width: 36, height: 48 })
    expect(spotlightBounds(rect, -25, { width: 100, height: 48 })).toMatchObject({ width: 1, height: 0 })
    expect(spotlightBounds(rect, -26, { width: 100, height: 48 })).toMatchObject({ width: 0, height: 0 })
    expect(measureGuideTarget(null)).toBeNull()
    expect(measureGuideTarget({ getBoundingClientRect: () => ({ ...rect, width: 0 }) } as unknown as Element)).toBeNull()
    expect(measureGuideTarget({ getBoundingClientRect: () => rect } as unknown as Element)).toEqual(rect)
  })

  it('blocks real input with removable non-passive listeners and permits scripted guide clicks', () => {
    const target = { addEventListener: vi.fn(), removeEventListener: vi.fn() }
    const types = ['wheel', 'touchstart', 'click']
    setGuideCaptureListeners(target as unknown as EventTarget, types, blockGuideInteraction, true)
    expect(target.addEventListener.mock.calls).toEqual([
      ['wheel', blockGuideInteraction, { capture: true, passive: false }],
      ['touchstart', blockGuideInteraction, { capture: true, passive: false }],
      ['click', blockGuideInteraction, true],
    ])
    const event = {
      isTrusted: false, cancelable: true,
      preventDefault: vi.fn(), stopImmediatePropagation: vi.fn(), stopPropagation: vi.fn(),
    }
    blockGuideInteraction(event as unknown as Event)
    expect(event.stopImmediatePropagation).not.toHaveBeenCalled()
    event.isTrusted = true
    blockGuideInteraction(event as unknown as Event)
    expect(event.preventDefault).toHaveBeenCalledOnce()
    expect(event.stopImmediatePropagation).toHaveBeenCalledOnce()
    expect(event.stopPropagation).toHaveBeenCalledOnce()
    setGuideCaptureListeners(target as unknown as EventTarget, types, blockGuideInteraction, false)
    expect(target.removeEventListener.mock.calls).toEqual(types.map(type => [type, blockGuideInteraction, true]))
  })
})
