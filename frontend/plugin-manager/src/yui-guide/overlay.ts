import { guideTargetCenter, measureGuideTarget, spotlightBounds } from '../../../shared-yui-guide/geometry'
import { clamp } from '../../../shared-yui-guide/narration'
import { injectStyle, ROOT_ID } from './styles'
import type { DashboardGuideHost } from './host'

export const DEFAULT_CURSOR_CLICK_VISIBLE_MS = 420
const MIN_SPOTLIGHT_RADIUS = 4
const SVG_NS = 'http://www.w3.org/2000/svg'
const BACKDROP_MASK_ID = `${ROOT_ID}-mask`
const DEFAULT_SPOTLIGHT_PADDING = 6
const BACKDROP_CUTOUT_INSET = 4
const CONTROL_BANNER_TEXT_KEY = 'tutorial.yuiGuide.controlBanner'
const CONTROL_BANNER_FALLBACK_TEXT = 'The neko is controlling the mouse'
const CONTROL_BANNER_INTERRUPT_EMPHASIS_MS = 2000

type SpotlightRect = {
  left: number
  top: number
  width: number
  height: number
  radius: number
  padding: number
}

function resolveControlBannerText(translate: DashboardGuideHost['translate']) {
  try {
    const translated = translate(CONTROL_BANNER_TEXT_KEY)
    if (
      typeof translated === 'string'
      && translated.trim()
      && translated !== CONTROL_BANNER_TEXT_KEY
    ) {
      return translated
    }
  } catch (_) {}

  return CONTROL_BANNER_FALLBACK_TEXT
}

function createSvgElement<K extends keyof SVGElementTagNameMap>(
  tagName: K,
  className?: string,
) {
  const element = document.createElementNS(SVG_NS, tagName)
  if (className) {
    element.setAttribute('class', className)
  }
  return element
}

function readSpotlightNumberAttr(element: Element | null, attributeName: string) {
  if (!element || !attributeName || typeof element.getAttribute !== 'function') {
    return null
  }

  const rawValue = element.getAttribute(attributeName)
  const value = Number.parseFloat(rawValue || '')
  return Number.isFinite(value) ? value : null
}

function ensurePluginSpotlightDecorations(spotlight: HTMLDivElement | null) {
  if (!spotlight) {
    return
  }

  let chrome = spotlight.querySelector('.yui-guide-plugin-spotlight-chrome') as HTMLDivElement | null
  if (!chrome) {
    chrome = document.createElement('div')
    chrome.className = 'yui-guide-plugin-spotlight-chrome'
    spotlight.appendChild(chrome)
  } else if (!(chrome instanceof HTMLDivElement)) {
    chrome = null
  }

  if (!spotlight.querySelector('.yui-guide-plugin-spotlight-sweep')) {
    const sweep = document.createElement('span')
    sweep.className = 'yui-guide-plugin-spotlight-sweep'
    spotlight.appendChild(sweep)
  }

  if (!spotlight.querySelector('.yui-guide-plugin-spotlight-ear-left')) {
    const earLeft = document.createElement('div')
    earLeft.className = 'yui-guide-plugin-spotlight-decoration yui-guide-plugin-spotlight-ear-left'
    spotlight.appendChild(earLeft)
  }

  if (!spotlight.querySelector('.yui-guide-plugin-spotlight-ear-right')) {
    const earRight = document.createElement('div')
    earRight.className = 'yui-guide-plugin-spotlight-decoration yui-guide-plugin-spotlight-ear-right'
    spotlight.appendChild(earRight)
  }

  if (!spotlight.querySelector('.yui-guide-plugin-spotlight-paw')) {
    const paw = document.createElement('div')
    paw.className = 'yui-guide-plugin-spotlight-decoration yui-guide-plugin-spotlight-paw'
    spotlight.appendChild(paw)
  }
}

export class DashboardGuideOverlay {
  protected readonly host: DashboardGuideHost
  constructor(host: DashboardGuideHost) {
    this.host = host
  }

  root: HTMLDivElement | null = null
  backdrop: SVGSVGElement | null = null
  backdropBase: SVGRectElement | null = null
  backdropFill: SVGRectElement | null = null
  backdropCutout: SVGRectElement | null = null
  interactionShield: HTMLDivElement | null = null
  controlBanner: HTMLDivElement | null = null
  controlBannerEmphasisTimer: number | null = null
  controlBannerEmphasisActive = false
  renderedControlBannerText = ''
  renderedControlBannerVisible: boolean | null = null
  renderedControlBannerEmphasis: boolean | null = null
  spotlight: HTMLDivElement | null = null
  pointer: HTMLDivElement | null = null
  cursorPosition: { x: number; y: number } | null = null
  lastCursorTarget: { x: number; y: number } | null = null
  spotlightElement: Element | null = null
  scenePausedForResistance = false
  userCursorRevealSuppressed = false
  scenePauseResolvers: Array<() => void> = []
  cursorMotionToken = 0
  cursorTransitionActive = false
  spotlightRefreshRaf: number | null = null
  cursorClickResetTimer: number | null = null
  boundRefreshSpotlight = () => {
    if (!this.spotlightElement) {
      this.syncBackdropViewport()
      return
    }
    this.setSpotlight(this.spotlightElement)
  }
  boundScheduleSpotlightRefresh = () => {
    if (this.spotlightRefreshRaf !== null) {
      return
    }
    this.spotlightRefreshRaf = window.requestAnimationFrame(() => {
      this.spotlightRefreshRaf = null
      this.boundRefreshSpotlight()
    })
  }

  ensureRoot() {
    if (this.root && this.root.isConnected) {
      this.syncControlBanner()
      return
    }

    injectStyle(this.host.assets)

    const root = document.createElement('div')
    root.id = ROOT_ID

    const backdrop = createSvgElement('svg', 'yui-guide-plugin-backdrop')
    ;(backdrop as unknown as { hidden?: boolean }).hidden = true
    backdrop.style.display = 'none'
    const defs = createSvgElement('defs')
    const mask = createSvgElement('mask')
    mask.id = BACKDROP_MASK_ID
    mask.setAttribute('maskUnits', 'userSpaceOnUse')
    mask.setAttribute('maskContentUnits', 'userSpaceOnUse')

    const backdropBase = createSvgElement('rect')
    backdropBase.setAttribute('fill', 'white')

    const backdropCutout = createSvgElement('rect', 'yui-guide-plugin-backdrop-cutout')
    backdropCutout.setAttribute('fill', 'black')
    backdropCutout.setAttribute('visibility', 'hidden')
    ;(backdropCutout as unknown as { hidden?: boolean }).hidden = true
    backdropCutout.style.display = 'none'

    const backdropFill = createSvgElement('rect', 'yui-guide-plugin-backdrop-fill')
    backdropFill.setAttribute('fill', 'transparent')
    backdropFill.setAttribute('mask', `url(#${BACKDROP_MASK_ID})`)

    mask.appendChild(backdropBase)
    mask.appendChild(backdropCutout)
    defs.appendChild(mask)
    backdrop.appendChild(defs)
    backdrop.appendChild(backdropFill)

    const spotlight = document.createElement('div')
    spotlight.className = 'yui-guide-plugin-spotlight'
    spotlight.hidden = true
    ensurePluginSpotlightDecorations(spotlight)

    const pointer = document.createElement('div')
    pointer.className = 'yui-guide-plugin-pointer'
    pointer.setAttribute('aria-hidden', 'true')

    const interactionShield = document.createElement('div')
    interactionShield.className = 'yui-guide-plugin-interaction-shield'

    const controlBanner = document.createElement('div')
    controlBanner.className = 'yui-guide-plugin-control-banner'
    controlBanner.hidden = true
    controlBanner.setAttribute('role', 'status')
    controlBanner.setAttribute('aria-live', 'polite')
    controlBanner.setAttribute('data-yui-cursor-hidden', 'true')
    controlBanner.textContent = resolveControlBannerText(this.host.translate)

    root.appendChild(backdrop)
    root.appendChild(interactionShield)
    root.appendChild(spotlight)
    root.appendChild(pointer)
    root.appendChild(controlBanner)
    document.body.appendChild(root)

    this.root = root
    this.backdrop = backdrop
    this.backdropBase = backdropBase
    this.backdropFill = backdropFill
    this.backdropCutout = backdropCutout
    this.interactionShield = interactionShield
    this.controlBanner = controlBanner
    this.spotlight = spotlight
    this.pointer = pointer
    this.syncControlBanner()
    this.syncBackdropViewport()
  }

  syncControlBanner(active?: boolean) {
    if (!this.controlBanner) {
      return
    }

    const isVisible = active === undefined
      ? (
          document.documentElement.classList.contains('yui-taking-over')
          || document.body.classList.contains('yui-taking-over')
        )
      : active === true
    const isEmphasized = isVisible && this.controlBannerEmphasisActive === true
    const text = resolveControlBannerText(this.host.translate)

    if (
      this.renderedControlBannerText === text
      && this.renderedControlBannerVisible === isVisible
      && this.renderedControlBannerEmphasis === isEmphasized
      && this.controlBanner.hidden === !isVisible
      && this.controlBanner.classList.contains('is-visible') === isVisible
      && this.controlBanner.classList.contains('is-interrupt-emphasis') === isEmphasized
    ) {
      return
    }

    if (this.renderedControlBannerText !== text) {
      this.controlBanner.textContent = text
      this.renderedControlBannerText = text
    }
    this.controlBanner.hidden = !isVisible
    this.controlBanner.classList.toggle('is-visible', isVisible)
    this.controlBanner.classList.toggle('is-interrupt-emphasis', isEmphasized)
    this.renderedControlBannerVisible = isVisible
    this.renderedControlBannerEmphasis = isEmphasized
  }

  emphasizeControlBanner(durationMs = CONTROL_BANNER_INTERRUPT_EMPHASIS_MS) {
    if (
      !document.documentElement.classList.contains('yui-taking-over')
      && !document.body.classList.contains('yui-taking-over')
    ) {
      return
    }
    this.ensureRoot()
    if (this.controlBannerEmphasisTimer !== null) {
      window.clearTimeout(this.controlBannerEmphasisTimer)
      this.controlBannerEmphasisTimer = null
    }
    this.controlBannerEmphasisActive = true
    this.syncControlBanner(true)
    this.controlBannerEmphasisTimer = window.setTimeout(() => {
      this.controlBannerEmphasisTimer = null
      this.controlBannerEmphasisActive = false
      this.syncControlBanner()
    }, Math.max(0, Math.round(Number(durationMs) || CONTROL_BANNER_INTERRUPT_EMPHASIS_MS)))
  }

  getRect(element: Element | null) {
    return element instanceof HTMLElement ? measureGuideTarget(element) : null
  }

  getSpotlightRect(element: Element | null): SpotlightRect | null {
    const rect = this.getRect(element)
    if (!rect) {
      return null
    }

    const htmlElement = element instanceof HTMLElement ? element : null
    if (!htmlElement) {
      return null
    }

    const padding = readSpotlightNumberAttr(htmlElement, 'data-yui-guide-spotlight-padding')
      ?? DEFAULT_SPOTLIGHT_PADDING
    const { left, top, width, height } = spotlightBounds(rect, padding, {
      width: window.innerWidth,
      height: window.innerHeight,
    })

    let radius = 18
    try {
      const explicitRadius = readSpotlightNumberAttr(htmlElement, 'data-yui-guide-spotlight-radius')
      const parsedRadius = Number.isFinite(explicitRadius) && Number(explicitRadius) > 0
        ? Number(explicitRadius)
        : Number.parseFloat(window.getComputedStyle(htmlElement).borderTopLeftRadius || window.getComputedStyle(htmlElement).borderRadius || '')
      if (Number.isFinite(parsedRadius) && parsedRadius > 0) {
        radius = Math.max(MIN_SPOTLIGHT_RADIUS, parsedRadius + padding)
      }
    } catch (_) {}

    return {
      left,
      top,
      width,
      height,
      radius,
      padding,
    }
  }

  syncBackdropViewport() {
    const width = Math.max(1, Math.round(window.innerWidth || 0))
    const height = Math.max(1, Math.round(window.innerHeight || 0))

    this.backdrop?.setAttribute('viewBox', `0 0 ${width} ${height}`)
    for (const rect of [this.backdropBase, this.backdropFill]) {
      if (!rect) {
        continue
      }
      rect.setAttribute('x', '0')
      rect.setAttribute('y', '0')
      rect.setAttribute('width', String(width))
      rect.setAttribute('height', String(height))
    }
  }

  updateBackdropCutout(spotlightRect: SpotlightRect | null) {
    if (!this.backdropCutout) {
      if (this.backdrop) {
        ;(this.backdrop as unknown as { hidden?: boolean }).hidden = true
        this.backdrop.style.display = 'none'
      }
      return
    }

    if (!spotlightRect) {
      ;(this.backdropCutout as unknown as { hidden?: boolean }).hidden = true
      this.backdropCutout.setAttribute('visibility', 'hidden')
      this.backdropCutout.setAttribute('x', '0')
      this.backdropCutout.setAttribute('y', '0')
      this.backdropCutout.setAttribute('width', '0')
      this.backdropCutout.setAttribute('height', '0')
      this.backdropCutout.setAttribute('rx', '0')
      this.backdropCutout.setAttribute('ry', '0')
      this.backdropCutout.style.display = 'none'
      return
    }

    ;(this.backdropCutout as unknown as { hidden?: boolean }).hidden = false
    this.backdropCutout.setAttribute('visibility', 'visible')
    this.backdropCutout.style.removeProperty('display')
    const maxInset = Math.max(0, spotlightRect.padding)
    const inset = Math.max(0, Math.min(
      BACKDROP_CUTOUT_INSET,
      maxInset,
      Math.floor(spotlightRect.width / 2),
      Math.floor(spotlightRect.height / 2),
    ))
    const x = spotlightRect.left + inset
    const y = spotlightRect.top + inset
    const width = Math.max(0, spotlightRect.width - (inset * 2))
    const height = Math.max(0, spotlightRect.height - (inset * 2))
    const radius = Math.max(0, spotlightRect.radius - inset)
    this.backdropCutout.setAttribute('x', String(x))
    this.backdropCutout.setAttribute('y', String(y))
    this.backdropCutout.setAttribute('width', String(width))
    this.backdropCutout.setAttribute('height', String(height))
    this.backdropCutout.setAttribute('rx', String(radius))
    this.backdropCutout.setAttribute('ry', String(radius))
  }

  setSpotlight(element: Element | null) {
    this.ensureRoot()
    if (!this.spotlight) {
      return
    }

    this.spotlightElement = element
    this.syncBackdropViewport()

    const rect = this.getSpotlightRect(element)
    if (!rect) {
      this.spotlight.hidden = true
      this.spotlight.classList.remove('is-visible')
      this.updateBackdropCutout(null)
      return
    }

    this.spotlight.hidden = false
    this.spotlight.style.left = `${rect.left}px`
    this.spotlight.style.top = `${rect.top}px`
    this.spotlight.style.width = `${rect.width}px`
    this.spotlight.style.height = `${rect.height}px`
    this.spotlight.style.borderRadius = `${rect.radius}px`
    this.spotlight.classList.add('is-visible')
    this.updateBackdropCutout(rect)
  }

  clearSpotlight() {
    this.spotlightElement = null
    if (this.spotlight) {
      this.spotlight.hidden = true
      this.spotlight.classList.remove('is-visible')
      this.spotlight.style.left = '0px'
      this.spotlight.style.top = '0px'
      this.spotlight.style.width = '0px'
      this.spotlight.style.height = '0px'
      this.spotlight.style.borderRadius = '0px'
    }
    this.updateBackdropCutout(null)
  }

  activateOverlayShell() {
    this.ensureRoot()
    document.documentElement.classList.add('yui-guide-plugin-dashboard-running')
    document.documentElement.classList.add('yui-taking-over')
    document.body.classList.add('yui-guide-plugin-dashboard-running')
    document.body.classList.add('yui-taking-over')
    this.syncControlBanner(true)
  }

  showCursor(x: number, y: number) {
    this.activateOverlayShell()
    this.cursorPosition = { x, y }
    this.lastCursorTarget = { x, y }
    this.syncPointer()
  }

  getRenderedCursorPosition() {
    return this.cursorPosition
  }

  cancelCursorMotion() {
    this.cursorMotionToken += 1
    this.cursorTransitionActive = false
    this.setPointerTransitionDuration(0)
  }

  setPointerTransitionDuration(durationMs = 0) {
    if (!this.pointer) {
      return
    }

    this.pointer.style.setProperty(
      '--yui-guide-plugin-pointer-duration',
      `${Math.max(0, Math.round(durationMs))}ms`,
    )
  }

  syncPointer(durationMs = 0) {
    this.ensureRoot()
    if (!this.pointer) {
      return
    }

    this.setPointerTransitionDuration(durationMs)
    const position = this.cursorPosition
    if (!position || !Number.isFinite(position.x) || !Number.isFinite(position.y)) {
      this.pointer.classList.remove('is-visible')
      this.pointer.style.transform = 'translate3d(-9999px, -9999px, 0)'
      return
    }

    this.pointer.style.transform = `translate3d(${Math.round(position.x - 20)}px, ${Math.round(position.y - 18)}px, 0)`
    this.pointer.classList.add('is-visible')
  }

  moveCursor(
    x: number,
    y: number,
    durationMs = 480,
    isCurrent?: () => boolean,
    waitForSceneResume = true,
  ) {
    this.ensureRoot()
    if (!this.cursorPosition) {
      this.showCursor(x, y)
      return Promise.resolve(true)
    }

    const motionToken = ++this.cursorMotionToken
    this.cursorTransitionActive = true

    return new Promise<boolean>((resolve) => {
      let settled = false
      const finish = (completed: boolean) => {
        if (settled) {
          return
        }
        settled = true
        const finalize = async () => {
          if (motionToken === this.cursorMotionToken) {
            this.cursorTransitionActive = false
          }
          if (
            waitForSceneResume
            && this.scenePausedForResistance
            && (!isCurrent || isCurrent())
          ) {
            await this.waitUntilSceneResumed()
          }
          const didComplete = completed && motionToken === this.cursorMotionToken
          resolve(didComplete)
        }
        void finalize()
      }

      window.requestAnimationFrame(() => {
        if (motionToken !== this.cursorMotionToken) {
          finish(false)
          return
        }
        if (isCurrent && !isCurrent()) {
          finish(false)
          return
        }
        if (waitForSceneResume && this.scenePausedForResistance) {
          finish(false)
          return
        }
        this.cursorPosition = { x, y }
        this.lastCursorTarget = { x, y }
        this.syncPointer(durationMs)
      })
      window.setTimeout(() => finish(true), durationMs + 80)
    })
  }

  async moveCursorToElement(element: Element | null, durationMs = 480, isCurrent?: () => boolean) {
    const rect = this.getRect(element)
    if (!rect) {
      return false
    }

    const { x, y } = guideTargetCenter(rect)
    return this.moveCursor(x, y, durationMs, isCurrent)
  }

  async moveCursorToElementWithRecovery(element: Element | null, durationMs = 480, isCurrent?: () => boolean) {
    while (!isCurrent || isCurrent()) {
      const moved = await this.moveCursorToElement(element, durationMs, isCurrent)
      if (moved) {
        return true
      }
      if (this.scenePausedForResistance) {
        await this.waitUntilSceneResumed()
        continue
      }
      return false
    }

    return false
  }

  clickCursor(durationMs = DEFAULT_CURSOR_CLICK_VISIBLE_MS) {
    if (this.cursorClickResetTimer !== null) {
      window.clearTimeout(this.cursorClickResetTimer)
      this.cursorClickResetTimer = null
    }
    document.documentElement.classList.add('yui-taking-over')
    document.body.classList.add('yui-taking-over')
    this.pointer?.classList.add('is-pressed')
    this.cursorClickResetTimer = window.setTimeout(() => {
      this.cursorClickResetTimer = null
      this.resetCursorVisualState()
    }, Math.max(0, durationMs))
  }

  resetCursorVisualState() {
    if (this.cursorClickResetTimer !== null) {
      window.clearTimeout(this.cursorClickResetTimer)
      this.cursorClickResetTimer = null
    }
    this.pointer?.classList.remove('is-pressed')
    if (!this.userCursorRevealSuppressed) {
      document.documentElement.classList.remove('yui-user-cursor-revealed')
      document.body.classList.remove('yui-user-cursor-revealed')
    }
  }

  stopGhostCursorAnimation() {
    this.cancelCursorMotion()
    this.resetCursorVisualState()
    this.cursorTransitionActive = false
    this.cursorPosition = null
    this.lastCursorTarget = null
    this.syncPointer()
  }

  async animateScroll(container: HTMLElement, deltaY: number, durationMs: number, isCurrent?: () => boolean) {
    const startedAt = performance.now()
    const initialTop = container.scrollTop
    const targetTop = initialTop + deltaY
    let pausedAt: number | null = null
    let pausedDurationMs = 0

    return new Promise<void>((resolve) => {
      const tick = (now: number) => {
        if (isCurrent && !isCurrent()) {
          resolve()
          return
        }
        if (this.scenePausedForResistance) {
          if (pausedAt === null) {
            pausedAt = now
          }
          window.requestAnimationFrame(tick)
          return
        }
        if (pausedAt !== null) {
          pausedDurationMs += now - pausedAt
          pausedAt = null
        }
        const progress = clamp((now - startedAt - pausedDurationMs) / durationMs, 0, 1)
        container.scrollTop = initialTop + ((targetTop - initialTop) * progress)
        if (progress >= 1) {
          resolve()
          return
        }
        window.requestAnimationFrame(tick)
      }

      window.requestAnimationFrame(tick)
    })
  }

  async runEllipse(container: HTMLElement, durationMs: number, isCurrent?: () => boolean) {
    const rect = this.getRect(container)
    if (!rect) {
      return
    }

    const centerX = rect.left + rect.width * 0.55
    const centerY = rect.top + rect.height * 0.42
    const radiusX = Math.min(440, rect.width * 0.72)
    const radiusY = Math.min(224, rect.height * 0.4)
    const startX = centerX + radiusX
    const startY = centerY
    let ellipseMotionDurationMs = durationMs
    if (this.cursorPosition && Math.hypot(startX - this.cursorPosition.x, startY - this.cursorPosition.y) > 2) {
      const prepareMoveDurationMs = Math.min(
        Math.max(0, durationMs - 360),
        Math.min(1400, Math.max(700, Math.round(durationMs * 0.3))),
      )
      const prepared = await this.moveCursor(
        startX,
        startY,
        prepareMoveDurationMs,
        isCurrent,
      )
      if (!prepared || (isCurrent && !isCurrent())) {
        return
      }
      ellipseMotionDurationMs = Math.max(0, durationMs - prepareMoveDurationMs)
    } else if (!this.cursorPosition) {
      this.showCursor(startX, startY)
    }
    if (ellipseMotionDurationMs <= 0) {
      return
    }

    const startedAt = performance.now()
    let pausedAt: number | null = null
    let pausedDurationMs = 0
    const motionToken = ++this.cursorMotionToken
    this.cursorTransitionActive = true

    try {
      await new Promise<void>((resolve) => {
        const tick = (now: number) => {
          if (motionToken !== this.cursorMotionToken || (isCurrent && !isCurrent())) {
            resolve()
            return
          }
          if (this.scenePausedForResistance) {
            if (pausedAt === null) {
              pausedAt = now
            }
            window.requestAnimationFrame(tick)
            return
          }
          if (pausedAt !== null) {
            pausedDurationMs += now - pausedAt
            pausedAt = null
          }
          const progress = clamp((now - startedAt - pausedDurationMs) / ellipseMotionDurationMs, 0, 1)
          const angle = progress * Math.PI * 2
          const x = centerX + Math.cos(angle) * radiusX
          const y = centerY + Math.sin(angle) * radiusY
          this.cursorPosition = { x, y }
          this.lastCursorTarget = { x, y }
          this.syncPointer(0)

          if (progress >= 1) {
            resolve()
            return
          }
          window.requestAnimationFrame(tick)
        }

        window.requestAnimationFrame(tick)
      })
    } finally {
      if (motionToken === this.cursorMotionToken) {
        this.cursorTransitionActive = false
      }
    }
  }

  resumeCurrentSceneAfterResistance() {
    if (!this.scenePausedForResistance) {
      return
    }
    this.scenePausedForResistance = false
    const resolvers = this.scenePauseResolvers.slice()
    this.scenePauseResolvers = []
    resolvers.forEach((resolve) => {
      try {
        resolve()
      } catch (_) {}
    })
  }

  waitUntilSceneResumed() {
    if (!this.scenePausedForResistance) {
      return Promise.resolve()
    }
    return new Promise<void>((resolve) => {
      this.scenePauseResolvers.push(resolve)
    })
  }

  setAngryVisual(isAngry: boolean) {
    this.root?.classList.toggle('is-angry', isAngry)
  }

  protected disposeOverlay() {
    this.cancelCursorMotion()
    this.resumeCurrentSceneAfterResistance()
    document.documentElement.classList.remove('yui-guide-plugin-dashboard-running')
    document.documentElement.removeAttribute('data-yui-guide-spotlight-padding')
    document.documentElement.classList.remove('yui-taking-over')
    document.documentElement.classList.remove('yui-resistance-cursor-reveal')
    document.documentElement.classList.remove('yui-user-cursor-revealed')
    document.body.classList.remove('yui-guide-plugin-dashboard-running')
    document.body.classList.remove('yui-taking-over')
    document.body.classList.remove('yui-resistance-cursor-reveal')
    document.body.classList.remove('yui-user-cursor-revealed')
    this.syncControlBanner(false)
    document
      .querySelector('[data-yui-guide-id="plugin-main"]')
      ?.removeAttribute('data-yui-guide-spotlight-padding')
    this.userCursorRevealSuppressed = false
    this.resetCursorVisualState()
    if (this.spotlightRefreshRaf !== null) {
      window.cancelAnimationFrame(this.spotlightRefreshRaf)
      this.spotlightRefreshRaf = null
    }
    window.removeEventListener('resize', this.boundScheduleSpotlightRefresh, true)
    window.removeEventListener('scroll', this.boundScheduleSpotlightRefresh, true)
    this.clearSpotlight()
    if (this.root && this.root.parentNode) {
      this.root.parentNode.removeChild(this.root)
    }
    const runtimeStyle = document.getElementById(`${ROOT_ID}-style`)
    if (runtimeStyle && runtimeStyle.parentNode) {
      runtimeStyle.parentNode.removeChild(runtimeStyle)
    }
    this.root = null
    this.backdrop = null
    this.backdropBase = null
    this.backdropFill = null
    this.backdropCutout = null
    this.interactionShield = null
    this.controlBanner = null
    if (this.controlBannerEmphasisTimer !== null) {
      window.clearTimeout(this.controlBannerEmphasisTimer)
      this.controlBannerEmphasisTimer = null
    }
    this.controlBannerEmphasisActive = false
    this.renderedControlBannerText = ''
    this.renderedControlBannerVisible = null
    this.renderedControlBannerEmphasis = null
    this.spotlight = null
    this.pointer = null
    this.cursorPosition = null
    this.spotlightElement = null
    this.lastCursorTarget = null
  }
}
