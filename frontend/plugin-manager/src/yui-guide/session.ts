import { createInterruptShakeMotion, getInterruptShakePoint, trackInterruptShakeMotion } from '../../../shared-yui-guide/gesture'
import { blockGuideInteraction, setGuideCaptureListeners } from '../../../shared-yui-guide/interaction'
import { ANGRY_EXIT_LINE, RESISTANCE_LINES, RESISTANCE_TEXT_KEYS, RESISTANCE_VOICE_KEYS, clamp, narrationResumeOffsetMs } from '../../../shared-yui-guide/narration'
import { createGuideOpener } from '../../../shared-yui-guide/opener'
import { GUIDE_EVENTS, hasPendingDashboardHandoff } from '../../../shared-yui-guide/protocol'
import { createGuideAudio, estimateSpeechDurationMs, wait, type GuideVoiceKey } from './audio'
import type { DashboardGuideHost, DesktopTutorialSkipPayload, ScreenRect, StartPayload } from './host'
import { DashboardGuideOverlay, DEFAULT_CURSOR_CLICK_VISIBLE_MS } from './overlay'

const {
  PLUGIN_DASHBOARD_READY_EVENT: READY_EVENT,
  PLUGIN_DASHBOARD_DONE_EVENT: DONE_EVENT,
  PLUGIN_DASHBOARD_INTERRUPT_REQUEST_EVENT: INTERRUPT_REQUEST_EVENT,
  PLUGIN_DASHBOARD_INTERRUPT_ACK_EVENT: INTERRUPT_ACK_EVENT,
  PLUGIN_DASHBOARD_SKIP_REQUEST_EVENT: SKIP_REQUEST_EVENT,
} = GUIDE_EVENTS

const INTERACTION_EVENTS = [
  'pointerdown', 'pointerup', 'mousedown', 'mouseup', 'touchstart', 'touchend',
  'touchmove', 'wheel', 'click', 'dblclick', 'contextmenu',
] as const

const PREACTIVATE_CLEANUP_MS = 8000
const DEFAULT_INTERRUPT_THROTTLE_MS = 500
const DEFAULT_PASSIVE_RESISTANCE_DISTANCE = 10
const DEFAULT_PASSIVE_RESISTANCE_SPEED_THRESHOLD = 0.2
const DEFAULT_PASSIVE_RESISTANCE_INTERVAL_MS = 140
const DEFAULT_USER_CURSOR_REVEAL_DISTANCE = 14
const DEFAULT_USER_CURSOR_REVEAL_INTERVAL_MS = 160
const DEFAULT_USER_CURSOR_REVEAL_MOVES = 2
const PLUGIN_DASHBOARD_MOVE_TO_MAIN_MS = 780
const PLUGIN_DASHBOARD_SCROLL_PHASE_MS = 2000
const PLUGIN_DASHBOARD_IDLE_ELLIPSE_MS = 1800
const PLUGIN_DASHBOARD_NARRATION_FINISH_FALLBACK_EXTRA_MS = 30000
// Negative values mean inward/inset padding for the plugin-main spotlight.
const PLUGIN_MAIN_SPOTLIGHT_INSET = -25

type ActiveNarration = {
  text: string
  voiceKey?: GuideVoiceKey
  audioUrl?: string
  resumeAudioOffsetMs: number
  interrupted: boolean
  cancelled: boolean
  playVersion: number
  resolve: () => void
}

type PendingInterruptAck = {
  requestId: string
  resolve: (success: boolean) => void
  timeoutId: number | null
}

export class DashboardGuideSession extends DashboardGuideOverlay {
  readonly opener: ReturnType<typeof createGuideOpener>
  private readonly audio: ReturnType<typeof createGuideAudio>

  constructor(host: DashboardGuideHost) {
    super(host)
    this.opener = createGuideOpener(host.openerOrigin, host.allowedOpenerOrigins)
    this.audio = createGuideAudio(host.getLocale)
  }

  activeSessionId = ''
  running = false
  interruptsEnabled = false
  homeNarrationFinished = false
  homeNarrationOwnedByOpener = false
  angryExitTriggered = false
  interruptCount = 0
  interruptShakeMotion = createInterruptShakeMotion()
  lastInterruptAt = 0
  lastPassiveResistanceAt = 0
  lastPointerPoint: { x: number; y: number; t: number; speed: number } | null = null
  lastInterruptScreenPoint: { x: number; y: number } | null = null
  resistanceCursorTimer: number | null = null
  userCursorRevealMoveCount = 0
  lastUserCursorRevealMoveAt = 0
  narrationResumeTimer: number | null = null
  homeNarrationResolvers: Array<() => void> = []
  cursorReactionInFlight = false
  activeNarration: ActiveNarration | null = null
  pendingInterruptAck: PendingInterruptAck | null = null
  preactivationTimeoutId: number | null = null
  homeSkipButtonScreenRect: ScreenRect | null = null
  desktopSkipButton: HTMLButtonElement | null = null
  desktopSkipButtonCleanup: (() => void) | null = null
  lastForwardedSkipAt = 0
  lastForwardedSkipScreenX = NaN
  lastForwardedSkipScreenY = NaN
  boundPointerMoveHandler = (event: PointerEvent | MouseEvent) => {
    this.handleInterrupt(event)
  }
  boundPointerDownHandler = (event: PointerEvent | MouseEvent) => {
    if (this.isPluginDashboardSkipControlTarget(event)) {
      return
    }
    if (this.forwardHomeSkipClick(event)) {
      return
    }
    this.onPointerDown(event)
  }
  boundInteractionGuard = (event: Event) => {
    if (!this.running || !event) {
      return
    }

    if (this.isPluginDashboardSkipControlTarget(event)) {
      return
    }

    if (this.forwardHomeSkipClick(event)) {
      return
    }

    blockGuideInteraction(event)
  }

  isCurrentRun(sessionId: string) {
    return this.running && this.activeSessionId === sessionId
  }

  hasPendingPluginDashboardHandoff() {
    return hasPendingDashboardHandoff()
  }

  clearPreactivationTimeout() {
    if (this.preactivationTimeoutId !== null) {
      window.clearTimeout(this.preactivationTimeoutId)
      this.preactivationTimeoutId = null
    }
  }

  preactivatePendingOverlay() {
    if (!window.opener || window.opener.closed) {
      return false
    }
    if (!this.hasPendingPluginDashboardHandoff()) {
      return false
    }

    this.activateOverlayShell()
    this.clearPreactivationTimeout()
    this.preactivationTimeoutId = window.setTimeout(() => {
      this.preactivationTimeoutId = null
      if (this.running) {
        return
      }
      this.cleanup()
    }, PREACTIVATE_CLEANUP_MS)
    return true
  }

  hasDesktopTutorialSkipBridge() {
    return !!(
      window.nekoYuiGuideDesktopBridge
      && typeof window.nekoYuiGuideDesktopBridge.requestTutorialSkip === 'function'
    )
  }

  hasDesktopTutorialInterruptBridge() {
    return !!(
      window.nekoYuiGuideDesktopBridge
      && typeof window.nekoYuiGuideDesktopBridge.requestTutorialInterrupt === 'function'
    )
  }

  isPluginDashboardSkipControlTarget(event: Event) {
    const target = event.target
    return !!(
      target
      && target instanceof Element
      && target.closest('[data-yui-plugin-dashboard-skip-control="true"]')
    )
  }

  canRequestHomeInterruptPlayback() {
    if (this.hasDesktopTutorialInterruptBridge()) {
      return true
    }
    return !!(
      window.opener
      && !window.opener.closed
      && this.opener.targetOrigin()
    )
  }

  requestPluginDashboardSkip(detail?: Record<string, unknown>) {
    const normalizedDetail = detail && typeof detail === 'object' ? detail : {}
    const detailReason = normalizedDetail.reason
    const normalizedReason = typeof detailReason === 'string' && detailReason.trim()
      ? detailReason.trim()
      : 'skip'
    const payload: DesktopTutorialSkipPayload = {
      sessionId: this.activeSessionId,
      reason: normalizedReason,
      source: 'plugin_dashboard',
      detail: normalizedDetail,
    }
    const bridge = window.nekoYuiGuideDesktopBridge
    if (bridge && typeof bridge.requestTutorialSkip === 'function') {
      try {
        const result = bridge.requestTutorialSkip(payload)
        if (result && typeof (result as Promise<boolean>).then === 'function') {
          void (result as Promise<boolean>).then((handled) => {
            if (!handled) {
              this.notify(SKIP_REQUEST_EVENT, this.activeSessionId, normalizedDetail)
            }
          }).catch(() => {
            this.notify(SKIP_REQUEST_EVENT, this.activeSessionId, normalizedDetail)
          })
          return true
        }
        if (result === true) {
          return true
        }
      } catch (_) {}
    }

    this.notify(SKIP_REQUEST_EVENT, this.activeSessionId, normalizedDetail)
    return true
  }

  ensureDesktopSkipButton() {
    if (!this.root || this.desktopSkipButton || !this.hasDesktopTutorialSkipBridge()) {
      return
    }

    const button = document.createElement('button')
    button.type = 'button'
    const locale = this.audio.resolveGuideLocale()
    const labelByLocale: Record<string, string> = {
      zh: '跳过',
      en: 'Skip',
      ja: 'スキップ',
      ko: '건너뛰기',
      ru: 'Пропустить',
      es: 'Saltar',
      pt: 'Pular',
    }
    const label = labelByLocale[locale] || 'Skip'
    button.textContent = label
    button.setAttribute('aria-label', label)
    button.setAttribute('data-yui-plugin-dashboard-skip-control', 'true')
    button.style.position = 'fixed'
    button.style.top = '18px'
    button.style.right = '18px'
    button.style.zIndex = '2147483647'
    button.style.pointerEvents = 'auto'
    button.style.border = '0'
    button.style.borderRadius = '999px'
    button.style.padding = '8px 14px'
    button.style.background = 'rgba(8, 18, 44, 0.86)'
    button.style.color = '#eef7ff'
    button.style.boxShadow = '0 10px 28px rgba(8, 17, 40, 0.28)'
    button.style.fontSize = '13px'
    button.style.fontWeight = '600'
    button.style.cursor = 'pointer'

    let skipHandled = false
    const stopSkipEvent = (event: Event) => {
      if (typeof event.stopImmediatePropagation === 'function') {
        event.stopImmediatePropagation()
      }
      if (typeof event.stopPropagation === 'function') {
        event.stopPropagation()
      }
    }
    const handleSkip = (event: Event) => {
      if (typeof event.preventDefault === 'function') {
        event.preventDefault()
      }
      stopSkipEvent(event)
      if (skipHandled) {
        return
      }
      skipHandled = true
      button.setAttribute('aria-disabled', 'true')
      button.style.opacity = '0.72'
      this.requestPluginDashboardSkip({
        source: 'plugin_dashboard_button',
      })
    }

    button.addEventListener('pointerdown', stopSkipEvent)
    button.addEventListener('pointerup', stopSkipEvent)
    button.addEventListener('mousedown', stopSkipEvent)
    button.addEventListener('mouseup', stopSkipEvent)
    button.addEventListener('touchstart', stopSkipEvent)
    button.addEventListener('touchend', stopSkipEvent)
    button.addEventListener('click', handleSkip)
    this.root.appendChild(button)
    this.desktopSkipButton = button
    this.desktopSkipButtonCleanup = () => {
      button.removeEventListener('pointerdown', stopSkipEvent)
      button.removeEventListener('pointerup', stopSkipEvent)
      button.removeEventListener('mousedown', stopSkipEvent)
      button.removeEventListener('mouseup', stopSkipEvent)
      button.removeEventListener('touchstart', stopSkipEvent)
      button.removeEventListener('touchend', stopSkipEvent)
      button.removeEventListener('click', handleSkip)
    }
  }

  clearDesktopSkipButton() {
    if (this.desktopSkipButtonCleanup) {
      this.desktopSkipButtonCleanup()
    }
    this.desktopSkipButtonCleanup = null
    if (this.desktopSkipButton && this.desktopSkipButton.parentNode) {
      this.desktopSkipButton.parentNode.removeChild(this.desktopSkipButton)
    }
    this.desktopSkipButton = null
  }

  notify(type: string, sessionId: string, detail?: Record<string, unknown>, requestId?: string) {
    try {
      const targetOrigin = this.opener.targetOrigin()
      if (!targetOrigin) {
        return
      }
      window.opener?.postMessage({
        type,
        sessionId,
        requestId: requestId || undefined,
        detail: detail || undefined,
      }, targetOrigin)
    } catch (_) {}
  }

  clearPendingInterruptAck(success: boolean) {
    const pending = this.pendingInterruptAck
    if (!pending) {
      return
    }
    if (pending.timeoutId !== null) {
      window.clearTimeout(pending.timeoutId)
    }
    this.pendingInterruptAck = null
    try {
      pending.resolve(success)
    } catch (_) {}
  }

  handleInterruptAckData(data: unknown) {
    const payload = data && typeof data === 'object'
      ? data as { type?: unknown; requestId?: unknown }
      : null
    if (!payload || payload.type !== INTERRUPT_ACK_EVENT) {
      return
    }

    const pending = this.pendingInterruptAck
    const requestId = typeof payload.requestId === 'string'
      ? payload.requestId
      : ''
    if (!pending || !requestId || pending.requestId !== requestId) {
      return
    }

    this.clearPendingInterruptAck(true)
  }

  handleInterruptAckMessage(event: MessageEvent) {
    if (!this.opener.accepts(event)) {
      return
    }

    this.handleInterruptAckData(event.data)
  }

  handleDesktopInterruptAckEvent(event: Event) {
    const detail = (event as CustomEvent).detail
    this.handleInterruptAckData(detail)
  }

  handleDesktopNarrationFinishedEvent(event: Event) {
    const detail = (event as CustomEvent).detail
    const sessionId = detail && typeof detail.sessionId === 'string' ? detail.sessionId : ''
    if (sessionId) {
      this.markHomeNarrationFinished(sessionId)
    }
  }

  handleSystemCursorTemporaryRevealData(data: unknown) {
    const detail = data && typeof data === 'object' ? data as { sessionId?: unknown, durationMs?: unknown } : null
    if (!detail) {
      return
    }
    const sessionId = typeof detail?.sessionId === 'string' ? detail.sessionId : ''
    if (!sessionId || !this.isCurrentRun(sessionId)) {
      return
    }
    const durationMs = Number.isFinite(detail?.durationMs) ? Number(detail.durationMs) : undefined
    this.revealSystemCursorTemporarily(durationMs)
  }

  handleDesktopSystemCursorTemporaryRevealEvent(event: Event) {
    this.handleSystemCursorTemporaryRevealData((event as CustomEvent).detail)
  }

  async requestHomeInterruptPlayback(
    detail: {
      kind: 'interrupt_resist_light' | 'interrupt_angry_exit'
      text: string
      textKey: string
      voiceKey: GuideVoiceKey
      interruptCount: number
      x?: number
      y?: number
      screenX?: number
      screenY?: number
      viewportWidth?: number
      viewportHeight?: number
    },
  ) {
    this.clearPendingInterruptAck(false)
    const requestId = `plugin-dashboard-interrupt-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
    const timeoutExtraMs = detail.kind === 'interrupt_angry_exit'
      ? PLUGIN_DASHBOARD_NARRATION_FINISH_FALLBACK_EXTRA_MS
      : 4000
    const timeoutMs = clamp(
      estimateSpeechDurationMs(detail.text) + timeoutExtraMs,
      4000,
      detail.kind === 'interrupt_angry_exit' ? 60000 : 12000,
    )

    return new Promise<boolean>((resolve) => {
      const timeoutId = window.setTimeout(() => {
        if (!this.pendingInterruptAck || this.pendingInterruptAck.requestId !== requestId) {
          return
        }
        this.clearPendingInterruptAck(false)
      }, timeoutMs)

      this.pendingInterruptAck = {
        requestId,
        resolve,
        timeoutId,
      }

      const sendPostMessageFallback = () => {
        if (!this.pendingInterruptAck || this.pendingInterruptAck.requestId !== requestId) {
          return
        }

        if (!window.opener || window.opener.closed) {
          this.clearPendingInterruptAck(false)
          return
        }

        const targetOrigin = this.opener.targetOrigin()
        if (!targetOrigin) {
          this.clearPendingInterruptAck(false)
          return
        }

        try {
          this.notify(INTERRUPT_REQUEST_EVENT, this.activeSessionId, detail, requestId)
        } catch (_) {
          this.clearPendingInterruptAck(false)
        }
      }

      const bridge = window.nekoYuiGuideDesktopBridge
      if (bridge && typeof bridge.requestTutorialInterrupt === 'function') {
        try {
          const handled = bridge.requestTutorialInterrupt({
            sessionId: this.activeSessionId,
            reason: 'interrupt',
            source: 'plugin_dashboard',
            detail: {
              requestId,
              ...detail,
            },
          })
          void Promise.resolve(handled).then((result) => {
            if (result !== true) {
              sendPostMessageFallback()
            }
          }).catch(() => {
            sendPostMessageFallback()
          })
          return
        } catch (_) {}
      }

      sendPostMessageFallback()
    })
  }

  async waitForElement<T extends Element>(resolver: () => T | null, timeoutMs = 5000, isCurrent?: () => boolean) {
    const startedAt = Date.now()
    while ((!isCurrent || isCurrent()) && (Date.now() - startedAt) < timeoutMs) {
      const element = resolver()
      if (element) {
        return element
      }
      await wait(80)
    }
    return null
  }

  getHomeSkipForwardingTolerance(rect: ScreenRect) {
    const explicitTolerance = Number(rect.forwardingTolerance)
    if (Number.isFinite(explicitTolerance) && explicitTolerance >= 0) {
      return explicitTolerance
    }

    const coordinateSpace = String(rect.coordinateSpace || '').toLowerCase()
    const rawPadding = Number(rect.hitPadding)
    const basePadding = Number.isFinite(rawPadding) ? Math.max(0, rawPadding) : 0
    if (coordinateSpace === 'electron-window-bounds') {
      const platform = String(rect.platform || '').toLowerCase()
      if (platform === 'linux') return Math.max(8, Math.round(basePadding * 0.35))
      if (platform === 'macos') return Math.max(6, Math.round(basePadding * 0.25))
      return Math.max(4, Math.round(basePadding * 0.2))
    }
    return 6
  }

  getEventScreenPoint(event: Event) {
    if (
      typeof window.MouseEvent !== 'undefined'
      && event instanceof window.MouseEvent
    ) {
      return {
        screenX: Number(event.screenX),
        screenY: Number(event.screenY),
      }
    }

    if (
      typeof window.TouchEvent !== 'undefined'
      && event instanceof window.TouchEvent
    ) {
      const touch = event.changedTouches[0] || event.touches[0]
      if (touch) {
        return {
          screenX: Number(touch.screenX),
          screenY: Number(touch.screenY),
        }
      }
    }

    return null
  }

  isHomeSkipForwardActivationEvent(event: Event) {
    return (
      event.type === 'pointerdown'
      || event.type === 'mousedown'
      || event.type === 'touchstart'
      || event.type === 'click'
    )
  }

  forwardHomeSkipClick(event: Event) {
    if (!this.running || !event || !this.activeSessionId) {
      return false
    }
    if (!this.isHomeSkipForwardActivationEvent(event)) {
      return false
    }

    const rect = this.homeSkipButtonScreenRect
    if (!rect) {
      return false
    }

    const point = this.getEventScreenPoint(event)
    const screenX = point && Number.isFinite(point.screenX) ? point.screenX : NaN
    const screenY = point && Number.isFinite(point.screenY) ? point.screenY : NaN
    if (!Number.isFinite(screenX) || !Number.isFinite(screenY)) {
      return false
    }

    const tolerance = this.getHomeSkipForwardingTolerance(rect)
    if (
      screenX < rect.left - tolerance
      || screenX > rect.right + tolerance
      || screenY < rect.top - tolerance
      || screenY > rect.bottom + tolerance
    ) {
      return false
    }

    const now = Date.now()
    if (
      (now - this.lastForwardedSkipAt) < 700
      && Math.abs(screenX - this.lastForwardedSkipScreenX) <= 2
      && Math.abs(screenY - this.lastForwardedSkipScreenY) <= 2
    ) {
      if (typeof event.preventDefault === 'function') {
        event.preventDefault()
      }
      if (typeof event.stopImmediatePropagation === 'function') {
        event.stopImmediatePropagation()
      }
      if (typeof event.stopPropagation === 'function') {
        event.stopPropagation()
      }
      return true
    }

    if (typeof event.preventDefault === 'function') {
      event.preventDefault()
    }
    if (typeof event.stopImmediatePropagation === 'function') {
      event.stopImmediatePropagation()
    }
    if (typeof event.stopPropagation === 'function') {
      event.stopPropagation()
    }

    this.lastForwardedSkipAt = now
    this.lastForwardedSkipScreenX = screenX
    this.lastForwardedSkipScreenY = screenY
    this.requestPluginDashboardSkip({
      source: 'plugin_dashboard',
      screenX,
      screenY,
      coordinateSpace: rect.coordinateSpace || '',
      platform: rect.platform || '',
    })
    return true
  }

  async speakLine(
    text: string,
    options?: {
      voiceKey?: GuideVoiceKey
      audioUrl?: string
      startAtMs?: number
    },
  ) {
    await this.audio.speak(text, options)
  }

  pauseCurrentSceneForResistance() {
    if (this.scenePausedForResistance) {
      return
    }
    this.scenePausedForResistance = true
    this.cancelCursorMotion()
    this.resetInterruptShakeMotion()
  }

  markHomeNarrationFinished(sessionId: string) {
    if (!this.isCurrentRun(sessionId) || this.homeNarrationFinished) {
      return
    }

    this.homeNarrationFinished = true
    this.homeNarrationOwnedByOpener = false
    const resolvers = this.homeNarrationResolvers.slice()
    this.homeNarrationResolvers = []
    resolvers.forEach((resolve) => {
      try {
        resolve()
      } catch (_) {}
    })
  }

  waitForHomeNarrationFinished(sessionId: string, isCurrent?: () => boolean) {
    if (this.homeNarrationFinished) {
      return Promise.resolve(true)
    }

    return new Promise<boolean>((resolve) => {
      this.homeNarrationResolvers.push(() => {
        resolve(!isCurrent || isCurrent())
      })
    })
  }

  clearNarrationResumeTimer() {
    if (this.narrationResumeTimer !== null) {
      window.clearTimeout(this.narrationResumeTimer)
      this.narrationResumeTimer = null
    }
  }

  cancelActiveNarration() {
    this.clearNarrationResumeTimer()
    const narration = this.activeNarration
    if (!narration) {
      this.audio.stop()
      return
    }

    narration.cancelled = true
    narration.interrupted = false
    this.activeNarration = null
    this.audio.stop()
    try {
      narration.resolve()
    } catch (_) {}
  }

  playNarration(narration: ActiveNarration) {
    const playVersion = narration.playVersion + 1
    narration.playVersion = playVersion

    void this.speakLine(narration.text, {
      voiceKey: narration.voiceKey,
      audioUrl: narration.audioUrl,
      startAtMs: narration.resumeAudioOffsetMs,
    }).then(() => {
      if (
        this.activeNarration !== narration
        || narration.cancelled
        || narration.playVersion !== playVersion
      ) {
        return
      }
      if (narration.interrupted) {
        return
      }

      narration.resumeAudioOffsetMs = 0
      this.activeNarration = null
      try {
        narration.resolve()
      } catch (_) {}
    }).catch(() => {
      if (this.activeNarration !== narration || narration.cancelled) {
        return
      }

      this.activeNarration = null
      try {
        narration.resolve()
      } catch (_) {}
    })
  }

  startNarration(
    text: string,
    options?: {
      voiceKey?: GuideVoiceKey
      audioUrl?: string
    },
  ) {
    const content = typeof text === 'string' ? text.trim() : ''
    if (!content) {
      return Promise.resolve()
    }

    this.cancelActiveNarration()
    return new Promise<void>((resolve) => {
      const narration: ActiveNarration = {
        text: content,
        voiceKey: options?.voiceKey,
        audioUrl: options?.audioUrl,
        resumeAudioOffsetMs: 0,
        interrupted: false,
        cancelled: false,
        playVersion: 0,
        resolve,
      }
      this.activeNarration = narration
      this.playNarration(narration)
    })
  }

  interruptNarrationForResistance() {
    const narration = this.activeNarration
    if (!narration || narration.cancelled) {
      if (!this.audio.active) {
        return false
      }

      this.clearNarrationResumeTimer()
      this.audio.stop()
      return true
    }
    if (narration.interrupted) {
      return true
    }

    narration.resumeAudioOffsetMs = this.getSafeNarrationResumeAudioOffsetMs(this.audio.currentAudio)
    narration.interrupted = true
    this.clearNarrationResumeTimer()
    this.audio.stop()
    return true
  }

  getSafeNarrationResumeAudioOffsetMs(audio: HTMLAudioElement | null) {
    return audio ? narrationResumeOffsetMs(audio.currentTime * 1000, audio.duration * 1000) : 0
  }

  scheduleNarrationResume() {
    this.clearNarrationResumeTimer()

    const attemptResume = () => {
      const narration = this.activeNarration
      if (
        !narration
        || narration.cancelled
        || !narration.interrupted
        || !this.running
        || this.angryExitTriggered
      ) {
        return
      }

      const lastMotionAt = this.lastPointerPoint && Number.isFinite(this.lastPointerPoint.t)
        ? this.lastPointerPoint.t
        : 0
      if ((Date.now() - lastMotionAt) < 720) {
        this.narrationResumeTimer = window.setTimeout(attemptResume, 240)
        return
      }

      narration.interrupted = false
      this.playNarration(narration)
    }

    this.narrationResumeTimer = window.setTimeout(attemptResume, 720)
  }

  async waitForSceneDelay(delayMs: number, isCurrent?: () => boolean) {
    const totalMs = Number.isFinite(delayMs) ? Math.max(0, delayMs) : 0
    if (totalMs <= 0) {
      return true
    }

    let remainingMs = totalMs
    let lastTickAt = Date.now()
    while (remainingMs > 0) {
      if (isCurrent && !isCurrent()) {
        return false
      }
      if (this.scenePausedForResistance) {
        await this.waitUntilSceneResumed()
        lastTickAt = Date.now()
        continue
      }

      const sliceMs = Math.min(remainingMs, 80)
      await wait(sliceMs)
      const now = Date.now()
      remainingMs = Math.max(0, remainingMs - (now - lastTickAt))
      lastTickAt = now
    }

    return !isCurrent || isCurrent()
  }

  maybePlayPassiveResistance(x: number, y: number, distance: number, speed: number, now: number) {
    if (this.cursorReactionInFlight || this.cursorTransitionActive) {
      return
    }
    if (distance < DEFAULT_PASSIVE_RESISTANCE_DISTANCE) {
      return
    }
    if (speed < DEFAULT_PASSIVE_RESISTANCE_SPEED_THRESHOLD) {
      return
    }
    if ((now - this.lastPassiveResistanceAt) < DEFAULT_PASSIVE_RESISTANCE_INTERVAL_MS) {
      return
    }
    this.lastPassiveResistanceAt = now
    void this.reactAwayFromUser(x, y)
  }

  async reactAwayFromUser(userX: number, userY: number) {
    if (this.cursorReactionInFlight) {
      return
    }
    const current = this.cursorPosition
    if (!current) {
      return
    }
    this.cursorReactionInFlight = true
    const dx = userX - current.x
    const dy = userY - current.y
    const distance = Math.max(1, Math.hypot(dx, dy))
    const reactionDistance = clamp(distance * 0.12, 6, 18)
    const targetX = current.x - ((dx / distance) * reactionDistance)
    const targetY = current.y - ((dy / distance) * reactionDistance)
    const returnTarget = this.lastCursorTarget || current

    try {
      await this.moveCursor(targetX, targetY, 80, undefined, false)
      if (!this.running || this.angryExitTriggered) {
        return
      }
      await this.moveCursor(returnTarget.x, returnTarget.y, 180, undefined, false)
    } finally {
      this.cursorReactionInFlight = false
    }
  }

  async resistTo(userX: number, userY: number) {
    const current = this.cursorPosition
    if (!current) {
      return
    }
    const dx = userX - current.x
    const dy = userY - current.y
    const distance = Math.max(1, Math.hypot(dx, dy))
    const pullDistance = clamp(distance * 0.22, 12, 36)
    const pullX = current.x + ((dx / distance) * pullDistance)
    const pullY = current.y + ((dy / distance) * pullDistance)
    const returnTarget = this.lastCursorTarget || current

    await this.moveCursor(pullX, pullY, 120, undefined, false)
    this.clickCursor()
    if (!this.running || this.angryExitTriggered) {
      return
    }
    await this.moveCursor(returnTarget.x, returnTarget.y, 260, undefined, false)
  }

  resetInterruptShakeMotion() {
    this.interruptShakeMotion = createInterruptShakeMotion()
  }

  getInterruptShakePoint(event: MouseEvent, now: number) {
    return getInterruptShakePoint(event, now)
  }

  trackInterruptShakeMotion(point: { x: number; y: number; at: number }) {
    return trackInterruptShakeMotion(this.interruptShakeMotion, point) !== null
  }

  onPointerDown(event: MouseEvent) {
    if (!event) {
      return
    }
    const x = Number.isFinite(event.clientX) ? event.clientX : null
    const y = Number.isFinite(event.clientY) ? event.clientY : null
    if (x === null || y === null) {
      return
    }
    this.lastPointerPoint = {
      x,
      y,
      t: Date.now(),
      speed: 0,
    }
    this.resetInterruptShakeMotion()
  }

  handleInterrupt(event: MouseEvent) {
    if (
      !this.running
      || this.angryExitTriggered
      || this.scenePausedForResistance
      || !this.interruptsEnabled
      || !event
    ) {
      return
    }

    const x = Number.isFinite(event.clientX) ? event.clientX : null
    const y = Number.isFinite(event.clientY) ? event.clientY : null
    if (x === null || y === null) {
      return
    }

    if (!document.body.classList.contains('yui-taking-over')) {
      return
    }

    if (!this.canRequestHomeInterruptPlayback() && typeof document.hasFocus === 'function' && !document.hasFocus()) {
      return
    }

    if (event.type === 'mousemove') {
      const movementX = Number.isFinite(event.movementX) ? event.movementX : null
      const movementY = Number.isFinite(event.movementY) ? event.movementY : null
      if (movementX !== null && movementY !== null && Math.hypot(movementX, movementY) <= 0) {
        return
      }
    }

    const now = Date.now()
    const shakePoint = this.getInterruptShakePoint(event, now)
    const previousPoint = this.lastPointerPoint
    if (!previousPoint || !Number.isFinite(previousPoint.t)) {
      this.lastPointerPoint = { x, y, t: now, speed: 0 }
      this.resetInterruptShakeMotion()
      this.trackInterruptShakeMotion(shakePoint)
      return
    }

    const dx = x - previousPoint.x
    const dy = y - previousPoint.y
    const distance = Math.hypot(dx, dy)
    const dt = Math.max(1, now - previousPoint.t)
    const speed = distance / dt

    this.lastPointerPoint = { x, y, t: now, speed }
    this.noteUserCursorRevealSuppressionAttempt(distance, now)
    this.maybePlayPassiveResistance(x, y, distance, speed, now)

    if (
      this.homeNarrationOwnedByOpener
      && !this.homeNarrationFinished
      && !this.canRequestHomeInterruptPlayback()
    ) {
      this.resetInterruptShakeMotion()
      return
    }

    if (!this.trackInterruptShakeMotion(shakePoint)) {
      return
    }
    this.resetInterruptShakeMotion()

    if ((now - this.lastInterruptAt) < DEFAULT_INTERRUPT_THROTTLE_MS) {
      return
    }
    this.lastInterruptAt = now
    this.interruptCount += 1
    this.cancelCursorMotion()

    if (this.interruptCount >= 4) {
      this.lastInterruptScreenPoint = null
      void this.abortAsAngryExit()
      return
    }

    const screenPoint = this.getEventScreenPoint(event)
    this.lastInterruptScreenPoint = screenPoint && Number.isFinite(screenPoint.screenX) && Number.isFinite(screenPoint.screenY)
      ? { x: screenPoint.screenX, y: screenPoint.screenY }
      : null
    void this.playLightResistance(x, y)
  }

  noteUserCursorRevealSuppressionAttempt(distance: number, now: number) {
    if (
      this.userCursorRevealSuppressed
      || !Number.isFinite(distance)
      || distance < DEFAULT_USER_CURSOR_REVEAL_DISTANCE
      || !document.body.classList.contains('yui-taking-over')
    ) {
      return
    }

    if ((now - this.lastUserCursorRevealMoveAt) < DEFAULT_USER_CURSOR_REVEAL_INTERVAL_MS) {
      return
    }

    this.lastUserCursorRevealMoveAt = now
    this.userCursorRevealMoveCount += 1
    if (this.userCursorRevealMoveCount >= DEFAULT_USER_CURSOR_REVEAL_MOVES) {
      this.suppressUserCursorReveal()
    }
  }

  suppressUserCursorReveal() {
    if (this.resistanceCursorTimer !== null) {
      window.clearTimeout(this.resistanceCursorTimer)
      this.resistanceCursorTimer = null
    }
    this.userCursorRevealSuppressed = true
    document.documentElement.classList.remove('yui-user-cursor-revealed')
    document.body.classList.remove('yui-user-cursor-revealed')
    document.documentElement.classList.remove('yui-resistance-cursor-reveal')
    document.body.classList.remove('yui-resistance-cursor-reveal')
  }

  clearUserCursorRevealSuppression() {
    if (this.resistanceCursorTimer !== null) {
      window.clearTimeout(this.resistanceCursorTimer)
      this.resistanceCursorTimer = null
    }
    this.userCursorRevealSuppressed = false
    this.userCursorRevealMoveCount = 0
    this.lastUserCursorRevealMoveAt = 0
    document.documentElement.classList.remove('yui-user-cursor-revealed')
    document.documentElement.classList.remove('yui-resistance-cursor-reveal')
    document.body.classList.remove('yui-user-cursor-revealed')
    document.body.classList.remove('yui-resistance-cursor-reveal')
  }

  suppressResistanceCursorReveal() {
    if (this.userCursorRevealSuppressed) {
      this.suppressUserCursorReveal()
      return
    }
    if (this.resistanceCursorTimer !== null) {
      window.clearTimeout(this.resistanceCursorTimer)
      this.resistanceCursorTimer = null
    }
    document.documentElement.classList.remove('yui-user-cursor-revealed')
    document.body.classList.remove('yui-user-cursor-revealed')
    document.documentElement.classList.remove('yui-resistance-cursor-reveal')
    document.body.classList.remove('yui-resistance-cursor-reveal')
  }

  revealSystemCursorTemporarily(durationMs = 2000) {
    const normalizedDurationMs = Math.min(10000, Math.max(0, Math.floor(Number(durationMs) || 0)))
    if (this.resistanceCursorTimer !== null) {
      window.clearTimeout(this.resistanceCursorTimer)
      this.resistanceCursorTimer = null
    }
    document.documentElement.classList.add('yui-user-cursor-revealed', 'yui-resistance-cursor-reveal')
    document.body.classList.add('yui-user-cursor-revealed', 'yui-resistance-cursor-reveal')
    this.resistanceCursorTimer = window.setTimeout(() => {
      this.resistanceCursorTimer = null
      this.suppressResistanceCursorReveal()
    }, normalizedDurationMs)
  }

  async playLightResistance(x: number, y: number) {
    if (this.scenePausedForResistance || this.angryExitTriggered) {
      return
    }

    const sessionAtStart = this.activeSessionId
    const isSameSession = () => this.running && this.activeSessionId === sessionAtStart

    this.pauseCurrentSceneForResistance()
    this.interruptNarrationForResistance()
    this.suppressResistanceCursorReveal()
    this.emphasizeControlBanner()

    const voiceIndex = Math.min(RESISTANCE_VOICE_KEYS.length - 1, Math.max(0, this.interruptCount - 1))
    const line = RESISTANCE_LINES[voiceIndex] || RESISTANCE_LINES[0]
    const voiceKey = RESISTANCE_VOICE_KEYS[voiceIndex] || RESISTANCE_VOICE_KEYS[0]
    const textKey = RESISTANCE_TEXT_KEYS[voiceIndex] || RESISTANCE_TEXT_KEYS[0]
    const screenPoint = this.lastInterruptScreenPoint
    this.lastInterruptScreenPoint = null
    const viewportWidth = Number.isFinite(window.innerWidth) && window.innerWidth > 0 ? window.innerWidth : undefined
    const viewportHeight = Number.isFinite(window.innerHeight) && window.innerHeight > 0 ? window.innerHeight : undefined
    const resistanceMotionPromise = this.resistTo(x, y)
    const handledByHome = await this.requestHomeInterruptPlayback({
      kind: 'interrupt_resist_light',
      text: line,
      textKey,
      voiceKey,
      interruptCount: this.interruptCount,
      x,
      y,
      ...(screenPoint ? { screenX: screenPoint.x, screenY: screenPoint.y } : {}),
      ...(viewportWidth && viewportHeight ? { viewportWidth, viewportHeight } : {}),
    })
    if (!isSameSession()) {
      return
    }
    if (!handledByHome) {
      await this.speakLine(line, { voiceKey })
      if (!isSameSession()) {
        return
      }
    }
    await resistanceMotionPromise.catch(() => {})
    if (!isSameSession()) {
      return
    }
    this.resumeCurrentSceneAfterResistance()
    if (this.activeNarration?.interrupted) {
      this.scheduleNarrationResume()
    }
  }

  async abortAsAngryExit() {
    if (this.angryExitTriggered || !this.running) {
      return
    }

    const sessionAtStart = this.activeSessionId
    const isSameSession = () => this.running && this.activeSessionId === sessionAtStart

    this.angryExitTriggered = true
    this.interruptsEnabled = false
    this.cancelActiveNarration()
    this.stopGhostCursorAnimation()
    this.resetInterruptShakeMotion()
    this.clearSpotlight()
    this.setAngryVisual(true)
    this.homeNarrationFinished = false
    const handledByHome = await this.requestHomeInterruptPlayback({
      kind: 'interrupt_angry_exit',
      text: ANGRY_EXIT_LINE,
      textKey: 'tutorial.yuiGuide.lines.interruptAngryExit',
      voiceKey: 'interrupt_angry_exit',
      interruptCount: this.interruptCount,
    })
    if (!isSameSession()) {
      return
    }
    if (!handledByHome) {
      await this.speakLine(ANGRY_EXIT_LINE, {
        voiceKey: 'interrupt_angry_exit',
      })
      if (!isSameSession()) {
        return
      }
    } else {
      const angryExitTimeoutMs = clamp(estimateSpeechDurationMs(ANGRY_EXIT_LINE) + 2000, 4000, 12000)
      const homeNarrationCompleted = await Promise.race([
        this.waitForHomeNarrationFinished(sessionAtStart, isSameSession),
        wait(angryExitTimeoutMs).then(() => isSameSession()),
      ])
      if (!homeNarrationCompleted || !isSameSession()) {
        return
      }
    }
    if (!isSameSession()) {
      return
    }
    this.requestPluginDashboardSkip({
      source: 'plugin_dashboard_angry_exit',
      reason: 'angry_exit',
      interruptCount: this.interruptCount,
    })
  }

  cleanup() {
    const narrationResolvers = this.homeNarrationResolvers.slice()
    this.homeNarrationResolvers = []
    narrationResolvers.forEach((resolve) => {
      try {
        resolve()
      } catch (_) {}
    })
    this.disposeOverlay()
    this.cancelActiveNarration()
    if (this.resistanceCursorTimer !== null) {
      window.clearTimeout(this.resistanceCursorTimer)
      this.resistanceCursorTimer = null
    }
    this.userCursorRevealMoveCount = 0
    this.lastUserCursorRevealMoveAt = 0
    this.clearPendingInterruptAck(false)
    this.lastForwardedSkipAt = 0
    this.lastForwardedSkipScreenX = NaN
    this.lastForwardedSkipScreenY = NaN
    window.removeEventListener('pointermove', this.boundPointerMoveHandler, true)
    window.removeEventListener('pointerdown', this.boundPointerDownHandler, true)
    setGuideCaptureListeners(document, INTERACTION_EVENTS, this.boundInteractionGuard, false)
    this.clearDesktopSkipButton()
    this.running = false
    this.activeSessionId = ''
    this.interruptsEnabled = false
    this.scenePausedForResistance = false
    this.homeNarrationFinished = false
    this.homeNarrationOwnedByOpener = false
    this.angryExitTriggered = false
    this.interruptCount = 0
    this.resetInterruptShakeMotion()
    this.lastInterruptAt = 0
    this.lastPassiveResistanceAt = 0
    this.lastPointerPoint = null
    this.lastInterruptScreenPoint = null
    this.narrationResumeTimer = null
    this.cursorReactionInFlight = false
    this.activeNarration = null
    this.pendingInterruptAck = null
    this.clearPreactivationTimeout()
    this.homeSkipButtonScreenRect = null
    this.homeNarrationResolvers = []
  }

  async run(sessionId: string, payload: StartPayload) {
    if (this.running && this.activeSessionId === sessionId) {
      return
    }

    this.clearPreactivationTimeout()
    this.cleanup()
    this.running = true
    this.activeSessionId = sessionId
    this.interruptCount = Number.isFinite(payload.interruptCount)
      ? Math.max(0, Math.floor(payload.interruptCount as number))
      : 0
    this.homeSkipButtonScreenRect = payload.skipButtonScreenRect
      && Number.isFinite(payload.skipButtonScreenRect.left)
      && Number.isFinite(payload.skipButtonScreenRect.top)
      && Number.isFinite(payload.skipButtonScreenRect.right)
      && Number.isFinite(payload.skipButtonScreenRect.bottom)
      ? {
          left: Math.round(payload.skipButtonScreenRect.left),
          top: Math.round(payload.skipButtonScreenRect.top),
          right: Math.round(payload.skipButtonScreenRect.right),
          bottom: Math.round(payload.skipButtonScreenRect.bottom),
          coordinateSpace: payload.skipButtonScreenRect.coordinateSpace,
          platform: payload.skipButtonScreenRect.platform,
          devicePixelRatio: payload.skipButtonScreenRect.devicePixelRatio,
          hitPadding: payload.skipButtonScreenRect.hitPadding,
          forwardingTolerance: payload.skipButtonScreenRect.forwardingTolerance,
          pointerProfile: payload.skipButtonScreenRect.pointerProfile || payload.platformCapabilities?.pointerProfile,
        }
      : null
    this.homeNarrationFinished = false
    this.homeNarrationOwnedByOpener = false
    const isCurrent = () => this.isCurrentRun(sessionId)
    this.activateOverlayShell()
    this.ensureDesktopSkipButton()
    window.addEventListener('resize', this.boundScheduleSpotlightRefresh, true)
    window.addEventListener('scroll', this.boundScheduleSpotlightRefresh, true)
    // 用 pointer 事件而非 mouse 事件采样：interactionGuard 把 touchstart/move/end 都拦掉了，
    // 单挂 mousemove/mousedown 会让触屏设备永远攒不到 interruptCount，被脚本接管到结束。
    // pointer 事件统一覆盖鼠标和触屏，capture 阶段先于 document 上的 interactionGuard 执行。
    window.addEventListener('pointermove', this.boundPointerMoveHandler, true)
    window.addEventListener('pointerdown', this.boundPointerDownHandler, true)
    setGuideCaptureListeners(document, INTERACTION_EVENTS, this.boundInteractionGuard, true)
    if (!isCurrent()) {
      return
    }
    this.showCursor(window.innerWidth / 2, Math.max(56, window.innerHeight / 2))

    const pluginButton = await this.waitForElement(
      () => document.querySelector('[data-yui-guide-id="sidebar-plugins"]') as HTMLElement | null,
      5000,
      isCurrent,
    )
    const mainContainer = await this.waitForElement(
      () => document.querySelector('[data-yui-guide-id="plugin-main"]') as HTMLElement | null,
      5000,
      isCurrent,
    )

    if (!isCurrent()) {
      return
    }

    if (!pluginButton || !mainContainer) {
      if (isCurrent()) {
        this.notify(DONE_EVENT, sessionId)
        this.cleanup()
      }
      return
    }

    mainContainer.setAttribute('data-yui-guide-spotlight-padding', String(PLUGIN_MAIN_SPOTLIGHT_INSET))

    if (!isCurrent()) {
      return
    }
    this.notify(READY_EVENT, sessionId)
    this.interruptsEnabled = true

    const pluginRect = this.getRect(pluginButton)
    const startX = pluginRect ? pluginRect.left + pluginRect.width / 2 - 56 : window.innerWidth / 2
    const startY = pluginRect ? pluginRect.top + pluginRect.height / 2 - 24 : window.innerHeight / 2
    if (!isCurrent()) {
      return
    }
    await this.moveCursor(startX, startY, 420, isCurrent)
    if (!isCurrent()) {
      return
    }
    this.setSpotlight(pluginButton)
    await this.moveCursorToElementWithRecovery(pluginButton, 700, isCurrent)
    if (!isCurrent()) {
      return
    }
    this.clickCursor(DEFAULT_CURSOR_CLICK_VISIBLE_MS)
    if (!(await this.waitForSceneDelay(DEFAULT_CURSOR_CLICK_VISIBLE_MS, isCurrent))) {
      return
    }
    pluginButton.click()
    if (!(await this.waitForSceneDelay(280, isCurrent))) {
      return
    }

    const totalNarrationDurationMs = await this.audio.resolveNarrationDurationMs(payload)
    const elapsedBeforeMotionMs = Number.isFinite(payload.narrationStartedAtMs)
      ? Math.max(0, Date.now() - Math.round(payload.narrationStartedAtMs as number))
      : 0
    const budgetMs = Math.max(0, totalNarrationDurationMs - elapsedBeforeMotionMs)
    this.homeNarrationOwnedByOpener = true
    const isCurrentWithoutAngryExit = () => isCurrent() && !this.angryExitTriggered
    const homeNarrationFallbackActiveMs = clamp(
      budgetMs + PLUGIN_DASHBOARD_NARRATION_FINISH_FALLBACK_EXTRA_MS,
      PLUGIN_DASHBOARD_NARRATION_FINISH_FALLBACK_EXTRA_MS,
      120000,
    )
    let homeNarrationFallbackTimer: number | null = null
    let homeNarrationFallbackCancelled = false
    let homeNarrationFallbackRemainingMs = homeNarrationFallbackActiveMs
    let homeNarrationFallbackLastTickAt = Date.now()
    const clearHomeNarrationFallbackTimer = () => {
      homeNarrationFallbackCancelled = true
      if (homeNarrationFallbackTimer !== null) {
        window.clearTimeout(homeNarrationFallbackTimer)
        homeNarrationFallbackTimer = null
      }
    }
    const tickHomeNarrationFallback = () => {
      if (
        homeNarrationFallbackCancelled
        || this.homeNarrationFinished
        || this.angryExitTriggered
        || !isCurrent()
      ) {
        return
      }

      const now = Date.now()
      const pausedForInterrupt = this.scenePausedForResistance || !!this.pendingInterruptAck
      if (!pausedForInterrupt) {
        homeNarrationFallbackRemainingMs -= Math.max(0, now - homeNarrationFallbackLastTickAt)
      }
      homeNarrationFallbackLastTickAt = now
      if (homeNarrationFallbackRemainingMs <= 0) {
        homeNarrationFallbackTimer = null
        this.markHomeNarrationFinished(sessionId)
        return
      }

      homeNarrationFallbackTimer = window.setTimeout(tickHomeNarrationFallback, 250)
    }
    homeNarrationFallbackTimer = window.setTimeout(tickHomeNarrationFallback, 250)
    const baseMoveToMainDurationMs = PLUGIN_DASHBOARD_MOVE_TO_MAIN_MS
    const baseScrollDownDurationMs = Math.round(PLUGIN_DASHBOARD_SCROLL_PHASE_MS / 2)
    const baseScrollUpDurationMs = PLUGIN_DASHBOARD_SCROLL_PHASE_MS - baseScrollDownDurationMs
    const fixedPartsDurationMs = baseMoveToMainDurationMs + baseScrollDownDurationMs + baseScrollUpDurationMs
    let moveToMainDurationMs = baseMoveToMainDurationMs
    let scrollDownDurationMs = baseScrollDownDurationMs
    let scrollUpDurationMs = baseScrollUpDurationMs
    let ellipseDurationMs = Math.max(0, budgetMs - fixedPartsDurationMs)
    if (budgetMs < fixedPartsDurationMs && fixedPartsDurationMs > 0) {
      const scale = budgetMs / fixedPartsDurationMs
      moveToMainDurationMs = Math.floor(baseMoveToMainDurationMs * scale)
      scrollDownDurationMs = Math.floor(baseScrollDownDurationMs * scale)
      scrollUpDurationMs = Math.max(0, Math.round(budgetMs) - moveToMainDurationMs - scrollDownDurationMs)
      ellipseDurationMs = 0
    }

    if (!isCurrentWithoutAngryExit()) {
      clearHomeNarrationFallbackTimer()
      return
    }
    this.setSpotlight(mainContainer)
    if (moveToMainDurationMs > 0) {
      await this.moveCursorToElementWithRecovery(mainContainer, moveToMainDurationMs, isCurrentWithoutAngryExit)
      if (!isCurrentWithoutAngryExit()) {
        clearHomeNarrationFallbackTimer()
        return
      }
    }
    if (scrollDownDurationMs > 0) {
      await this.animateScroll(mainContainer, 150, scrollDownDurationMs, isCurrentWithoutAngryExit)
      if (!isCurrentWithoutAngryExit()) {
        clearHomeNarrationFallbackTimer()
        return
      }
    }
    if (scrollUpDurationMs > 0) {
      await this.animateScroll(mainContainer, -150, scrollUpDurationMs, isCurrentWithoutAngryExit)
      if (!isCurrentWithoutAngryExit()) {
        clearHomeNarrationFallbackTimer()
        return
      }
    }
    if (ellipseDurationMs > 0) {
      await this.runEllipse(mainContainer, ellipseDurationMs, isCurrentWithoutAngryExit)
      if (!isCurrentWithoutAngryExit()) {
        clearHomeNarrationFallbackTimer()
        return
      }
    }

    while (isCurrentWithoutAngryExit() && !this.homeNarrationFinished) {
      this.setSpotlight(mainContainer)
      await this.runEllipse(mainContainer, PLUGIN_DASHBOARD_IDLE_ELLIPSE_MS, isCurrentWithoutAngryExit)
      if (!isCurrent()) {
        clearHomeNarrationFallbackTimer()
        return
      }
      if (this.angryExitTriggered) {
        clearHomeNarrationFallbackTimer()
        return
      }
      if (!this.homeNarrationFinished) {
        await wait(80)
      }
    }

    if (this.angryExitTriggered) {
      clearHomeNarrationFallbackTimer()
      return
    }

    try {
      if (!(await this.waitForHomeNarrationFinished(sessionId, isCurrent))) {
        return
      }
    } finally {
      clearHomeNarrationFallbackTimer()
    }
    if (!isCurrent()) {
      return
    }
    if (this.angryExitTriggered) {
      return
    }

    this.notify(DONE_EVENT, sessionId)
    if (!isCurrent()) {
      return
    }

    if (payload.closeOnDone !== false) {
      window.close()
    }

    if (!isCurrent()) {
      return
    }
    this.cleanup()
  }
}
