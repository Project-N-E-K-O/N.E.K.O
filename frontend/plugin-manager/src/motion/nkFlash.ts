/**
 * 晴窗与星辉「刚刚被点亮」交互动效（与主仓 static/neko-ui.js 对齐）。
 *
 * 原则（总纲 3.4 / 3.5）：
 * - 只在用户亲手操作的那一刻触发；程序设值、初始渲染、面板刚打开时不触发。
 * - 晴窗播 nk-wash（渐变从左铺过去）/ nk-twinkle（星轻转 90°）；
 * - 星辉播 nk-flare（瞬亮过曝 + 金光散开）/ nk-starburst + nk-sparks（星芒迸发）。
 * - 勾选框勾上播踩爪印，取消播肉垫抬起（is-just-unlit）。
 * - prefers-reduced-motion: reduce 时跳过，状态直接到位。
 */

const FLASH_CLASS = 'is-just-lit'
const UNFLASH_CLASS = 'is-just-unlit'
const FLASH_TIMEOUT_MS = 2400

const cleanupByElement = new WeakMap<Element, () => void>()
let delegationInstalled = false

function reducedMotion(): boolean {
  try {
    return typeof window !== 'undefined'
      && typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

function playMoment(element: Element | null | undefined, className: string): void {
  if (!element || !element.classList || !element.isConnected) return
  if (reducedMotion()) return

  const previous = cleanupByElement.get(element)
  if (previous) {
    previous()
    if (element instanceof HTMLElement) {
      void element.offsetWidth
    }
  }

  element.classList.add(className)

  let finished = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const done = () => {
    if (finished) return
    finished = true
    if (timer !== undefined) clearTimeout(timer)
    element.classList.remove(className)
    if (cleanupByElement.get(element) === done) {
      cleanupByElement.delete(element)
    }
  }

  timer = setTimeout(done, FLASH_TIMEOUT_MS)
  cleanupByElement.set(element, done)

  if (typeof element.getAnimations === 'function') {
    let running: Animation[] = []
    try {
      running = element.getAnimations({ subtree: true }).filter((animation) => {
        const effect = animation.effect as KeyframeEffect | null
        if (!effect || effect.target !== element) return false
        const timing =
          typeof effect.getComputedTiming === 'function' ? effect.getComputedTiming() : null
        return !!timing && Number.isFinite(timing.endTime)
      })
    } catch {
      running = []
    }
    if (running.length > 0) {
      void Promise.all(running.map((anim) => anim.finished.catch(() => {}))).then(done)
    } else {
      // No CSS animation bound (e.g. happy-dom or hidden element): release on next tick.
      setTimeout(done, 0)
    }
  }
}

/** 告诉样式库：此元素刚刚被用户点亮，按当前主题播放点亮与星芒动效。 */
export function nkFlash(element: Element | null | undefined): void {
  playMoment(element, FLASH_CLASS)
}

/** 告诉样式库：此勾选框刚刚被用户取消勾选，播放肉垫抬起动效。 */
export function nkFlashOff(element: Element | null | undefined): void {
  playMoment(element, UNFLASH_CLASS)
}

function scheduleAfterUpdate(task: () => void): void {
  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    window.requestAnimationFrame(() => window.requestAnimationFrame(task))
  } else {
    setTimeout(task, 32)
  }
}

/**
 * 为插件管理页的 Element Plus 与 `.nk-*` 控件挂载全局交互点亮委托。
 * 仅响应真实用户点击/变更，绝不影响程序设值或初次渲染。
 */
export function initNkInteractionFlash(): void {
  if (delegationInstalled || typeof document === 'undefined') return
  delegationInstalled = true

  document.addEventListener(
    'click',
    (event) => {
      const target = event.target instanceof Element ? event.target : null
      if (!target) return

      // 1. 主按钮（仅未禁用且非 plain/text/link）
      const primaryBtn = target.closest(
        '.el-button--primary:not(.is-plain, .is-text, .is-link, .is-disabled):not([disabled]), .nk-btn--primary:not([disabled])',
      )
      if (primaryBtn) {
        nkFlash(primaryBtn)
        return
      }

      // 2. 开关：仅从关到开时点亮 .el-switch__core
      const switchHost = target.closest('.el-switch:not(.is-disabled)')
      if (switchHost) {
        const wasOn = switchHost.classList.contains('is-checked')
        const core = switchHost.querySelector('.el-switch__core')
        if (!wasOn && core) {
          scheduleAfterUpdate(() => {
            if (switchHost.isConnected && switchHost.classList.contains('is-checked')) {
              nkFlash(core)
            }
          })
        }
        return
      }

      // 3. 勾选框：勾上踩爪印，取消抬起肉垫
      const checkboxHost = target.closest('.el-checkbox:not(.is-disabled)')
      if (checkboxHost) {
        const wasChecked = checkboxHost.classList.contains('is-checked')
        const inner = checkboxHost.querySelector('.el-checkbox__inner')
        if (inner) {
          scheduleAfterUpdate(() => {
            if (!checkboxHost.isConnected) return
            const isChecked = checkboxHost.classList.contains('is-checked')
            if (!wasChecked && isChecked) nkFlash(inner)
            else if (wasChecked && !isChecked) nkFlashOff(inner)
          })
        }
        return
      }

      // 4. 单选框：切到选中态时星转 / 迸星芒
      const radioHost = target.closest('.el-radio:not(.is-disabled)')
      if (radioHost) {
        const wasChecked = radioHost.classList.contains('is-checked')
        const inner = radioHost.querySelector('.el-radio__inner')
        if (!wasChecked && inner) {
          scheduleAfterUpdate(() => {
            if (radioHost.isConnected && radioHost.classList.contains('is-checked')) {
              nkFlash(inner)
            }
          })
        }
      }
    },
    true,
  )
}
