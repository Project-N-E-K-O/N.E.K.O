/**
 * 晴窗与星辉「刚刚被点亮」交互动效（与主仓 static/neko-ui.js 对齐）。
 * 仅在用户亲手操作时触发；prefers-reduced-motion: reduce 时跳过。
 */

const FLASH_CLASS = 'is-just-lit'
const UNFLASH_CLASS = 'is-just-unlit'
const FLASH_TIMEOUT_MS = 2400

const cleanupByElement = new WeakMap<Element, () => void>()
let delegationInstalled = false

function reducedMotion(): boolean {
  try {
    return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

function playMoment(el: Element | null | undefined, cls: string): void {
  if (!el?.classList || !el.isConnected || reducedMotion()) return
  const prev = cleanupByElement.get(el)
  if (prev) {
    prev()
    if (el instanceof HTMLElement) void el.offsetWidth
  }
  el.classList.add(cls)
  let ended = false
  const done = () => {
    if (ended) return
    ended = true
    clearTimeout(timer)
    el.classList.remove(cls)
    if (cleanupByElement.get(el) === done) cleanupByElement.delete(el)
  }
  const timer = setTimeout(done, FLASH_TIMEOUT_MS)
  cleanupByElement.set(el, done)

  if (typeof el.getAnimations === 'function') {
    let running: Animation[] = []
    try {
      running = el.getAnimations({ subtree: true }).filter((a) => {
        const eff = a.effect as KeyframeEffect | null
        const t = eff?.target === el ? eff.getComputedTiming?.() : null
        return Boolean(t && Number.isFinite(t.endTime))
      })
    } catch {
      running = []
    }
    if (running.length) void Promise.all(running.map((a) => a.finished.catch(() => {}))).then(done)
    else setTimeout(done, 0)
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

function afterPaint(fn: () => void): void {
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => requestAnimationFrame(fn))
  else setTimeout(fn, 32)
}

const TOGGLE_RULES: ReadonlyArray<[string, string, boolean, string?]> = [
  ['.el-switch:not(.is-disabled)', '.el-switch__core', false],
  ['.el-checkbox:not(.is-disabled)', '.el-checkbox__inner', true],
  ['.el-radio:not(.is-disabled)', '.el-radio__inner', false],
  ['.wb-segmented .el-radio-button:not(.is-disabled)', '.el-radio-button__inner', false, 'is-active'],
]

/** 为插件管理页的 Element Plus 与 `.nk-*` 控件挂载全局交互点亮委托。 */
export function initNkInteractionFlash(): void {
  if (delegationInstalled || typeof document === 'undefined') return
  delegationInstalled = true
  document.addEventListener(
    'click',
    (e) => {
      const target = e.target instanceof Element ? e.target : null
      if (!target) return
      const btn = target.closest(
        '.el-button--primary:not(.is-plain,.is-text,.is-link,.is-disabled,[disabled]),.nk-btn--primary:not([disabled]),.nk-seg > button:not([disabled])',
      )
      if (btn) return nkFlash(btn)
      for (const [hostSel, innerSel, allowOff, onCls = 'is-checked'] of TOGGLE_RULES) {
        const host = target.closest(hostSel)
        if (!host) continue
        const wasOn = host.classList.contains(onCls)
        const inner = host.querySelector(innerSel)
        if (inner && (!wasOn || allowOff)) {
          afterPaint(() => {
            if (!host.isConnected) return
            const isOn = host.classList.contains(onCls)
            if (!wasOn && isOn) nkFlash(inner)
            else if (allowOff && wasOn && !isOn) nkFlashOff(inner)
          })
        }
        return
      }
    },
    true,
  )
}
