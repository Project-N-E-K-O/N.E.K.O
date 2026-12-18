import { guideTargetCenter } from '../../../shared-yui-guide/geometry'
import { clamp } from '../../../shared-yui-guide/narration'
import { GuideStepRunner, type GuideStep } from '../../../shared-yui-guide/steps'
import type { DashboardGuideSession } from './session'

const LOCAL_TUTORIAL_ACTION_EVENT = 'neko:plugin-tutorial:action'

export type StartPluginDashboardTutorialOptions = {
  steps: GuideStep[]
  labels?: {
    skip?: string
    keyboardHint?: string
  }
}

export class PluginDashboardLocalTutorialRunner {
  private readonly runtime: DashboardGuideSession
  private readonly steps: GuideStepRunner<HTMLElement>
  private cleaned = false
  tooltip: HTMLDivElement | null = null
  titleEl: HTMLDivElement | null = null
  bodyEl: HTMLDivElement | null = null
  hintEl: HTMLDivElement | null = null
  skipButton: HTMLButtonElement | null = null
  shieldClickHandler: ((event: Event) => void) | null = null
  keydownHandler: ((event: KeyboardEvent) => void) | null = null

  constructor(runtime: DashboardGuideSession, navigate: (route: string) => Promise<void>) {
    this.runtime = runtime
    this.steps = new GuideStepRunner<HTMLElement>({
      findTarget: id => document.querySelector<HTMLElement>('[data-yui-guide-id="' + CSS.escape(id) + '"]'),
      begin: target => {
        const rect = runtime.getRect(target)
        const point = rect ? guideTargetCenter(rect) : { x: window.innerWidth / 2, y: window.innerHeight / 2 }
        runtime.showCursor(point.x, point.y)
      },
      navigate,
      dispatchAction: action => {
        window.dispatchEvent(new CustomEvent(LOCAL_TUTORIAL_ACTION_EVENT, { detail: { action } }))
      },
      present: (step, target) => {
        if (this.titleEl) this.titleEl.textContent = step.title || ''
        if (this.bodyEl) this.bodyEl.textContent = step.body || ''
        runtime.setSpotlight(target)
        this.positionTooltip(target)
      },
      move: (target, ms, current) => runtime.moveCursorToElementWithRecovery(target, ms, current),
      ellipse: (target, ms, current) => runtime.runEllipse(target, ms, current),
      click: () => runtime.clickCursor(),
      stop: () => runtime.cancelCursorMotion(),
    })
  }

  async start(options: StartPluginDashboardTutorialOptions) {
    const steps = Array.isArray(options.steps) ? options.steps.filter(Boolean) : []
    if (!steps.length) return
    try {
      this.runtime.activateOverlayShell()
      this.ensureTooltip(options.labels)
      this.bindAdvanceHandlers()
      await this.steps.play(steps)
    } catch (error) {
      console.warn('[PluginDashboardLocalTutorialRunner] 教程步骤执行失败:', error)
    } finally {
      this.cleanup()
    }
  }

  ensureTooltip(labels?: StartPluginDashboardTutorialOptions['labels']) {
    if (!this.runtime.root || this.tooltip) {
      return
    }

    const tooltip = document.createElement('div')
    tooltip.style.position = 'fixed'
    tooltip.style.right = '24px'
    tooltip.style.bottom = '24px'
    tooltip.style.width = 'min(360px, calc(100vw - 32px))'
    tooltip.style.padding = '16px 16px 14px'
    tooltip.style.borderRadius = '18px'
    tooltip.style.background = 'rgba(8, 18, 44, 0.92)'
    tooltip.style.border = '1px solid rgba(160, 214, 255, 0.35)'
    tooltip.style.boxShadow = '0 24px 80px rgba(8, 17, 40, 0.45)'
    tooltip.style.backdropFilter = 'blur(14px)'
    tooltip.style.color = '#eef7ff'
    tooltip.style.pointerEvents = 'auto'
    tooltip.style.zIndex = '2147483647'
    tooltip.style.fontFamily = 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'

    const titleEl = document.createElement('div')
    titleEl.style.fontSize = '16px'
    titleEl.style.fontWeight = '700'
    titleEl.style.lineHeight = '1.35'
    titleEl.style.marginBottom = '8px'

    const bodyEl = document.createElement('div')
    bodyEl.style.fontSize = '14px'
    bodyEl.style.lineHeight = '1.6'
    bodyEl.style.color = 'rgba(238, 247, 255, 0.92)'

    const footer = document.createElement('div')
    footer.style.display = 'flex'
    footer.style.alignItems = 'center'
    footer.style.justifyContent = 'space-between'
    footer.style.gap = '12px'
    footer.style.marginTop = '14px'

    const hintEl = document.createElement('div')
    hintEl.textContent = labels?.keyboardHint || ''
    hintEl.style.fontSize = '12px'
    hintEl.style.lineHeight = '1.45'
    hintEl.style.color = 'rgba(194, 219, 255, 0.78)'
    hintEl.style.flex = '1'

    const skipButton = document.createElement('button')
    skipButton.type = 'button'
    skipButton.textContent = labels?.skip || 'Skip'
    skipButton.setAttribute('data-yui-plugin-dashboard-skip-control', 'true')
    skipButton.style.border = '0'
    skipButton.style.borderRadius = '999px'
    skipButton.style.padding = '8px 14px'
    skipButton.style.background = 'rgba(107, 170, 255, 0.18)'
    skipButton.style.color = '#eef7ff'
    skipButton.style.fontSize = '13px'
    skipButton.style.fontWeight = '600'
    skipButton.style.cursor = 'pointer'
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
      this.cleanup()
    }
    skipButton.addEventListener('pointerdown', stopSkipEvent)
    skipButton.addEventListener('pointerup', stopSkipEvent)
    skipButton.addEventListener('mousedown', stopSkipEvent)
    skipButton.addEventListener('mouseup', stopSkipEvent)
    skipButton.addEventListener('touchstart', stopSkipEvent)
    skipButton.addEventListener('touchend', stopSkipEvent)
    skipButton.addEventListener('click', handleSkip)

    footer.appendChild(hintEl)
    footer.appendChild(skipButton)
    tooltip.appendChild(titleEl)
    tooltip.appendChild(bodyEl)
    tooltip.appendChild(footer)
    this.runtime.root.appendChild(tooltip)

    this.tooltip = tooltip
    this.titleEl = titleEl
    this.bodyEl = bodyEl
    this.hintEl = hintEl
    this.skipButton = skipButton
  }

  bindAdvanceHandlers() {
    const shield = this.runtime.interactionShield
    if (shield && !this.shieldClickHandler) {
      this.shieldClickHandler = () => this.steps.advance()
      shield.addEventListener('click', this.shieldClickHandler)
    }
    if (!this.keydownHandler) {
      this.keydownHandler = event => {
        if (event.key !== 'Enter' && event.key !== ' ') return
        if (this.steps.advance()) event.preventDefault()
      }
      window.addEventListener('keydown', this.keydownHandler, true)
    }
  }

  positionTooltip(target: HTMLElement | null) {
    if (!this.tooltip) {
      return
    }

    const rect = target ? this.runtime.getRect(target) : null
    const tooltipWidth = Math.min(360, Math.max(280, Math.round(window.innerWidth * 0.28)))
    this.tooltip.style.width = `${Math.min(tooltipWidth, window.innerWidth - 32)}px`

    if (!rect) {
      this.tooltip.style.left = ''
      this.tooltip.style.top = ''
      this.tooltip.style.right = '24px'
      this.tooltip.style.bottom = '24px'
      return
    }

    const margin = 16
    const tooltipRect = this.tooltip.getBoundingClientRect()
    const preferredTop = rect.bottom + 16
    const placeBelow = preferredTop + tooltipRect.height <= window.innerHeight - margin
    const left = clamp(rect.left + (rect.width / 2) - (tooltipRect.width / 2), margin, window.innerWidth - tooltipRect.width - margin)
    const top = placeBelow
      ? preferredTop
      : Math.max(margin, rect.top - tooltipRect.height - 16)

    this.tooltip.style.left = `${Math.round(left)}px`
    this.tooltip.style.top = `${Math.round(top)}px`
    this.tooltip.style.right = 'auto'
    this.tooltip.style.bottom = 'auto'
  }

  cleanup() {
    // Replacement, skip and a late finally block can all reach this method.
    // A cancelled runner must never remove the next runner's shared DOM.
    if (this.cleaned) return
    this.cleaned = true
    this.steps.cancel()

    if (this.runtime.interactionShield && this.shieldClickHandler) {
      this.runtime.interactionShield.removeEventListener('click', this.shieldClickHandler)
    }
    if (this.keydownHandler) {
      window.removeEventListener('keydown', this.keydownHandler, true)
    }

    this.shieldClickHandler = null
    this.keydownHandler = null
    this.tooltip = null
    this.titleEl = null
    this.bodyEl = null
    this.hintEl = null
    this.skipButton = null
    this.runtime.cleanup()
  }
}
