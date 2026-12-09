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

// 「刚刚被点亮」只对还亮着的东西有意义。这一下还没播完它就不亮了（同组的另一项被选中、导航切走、开关又被拨回去），
// 这一下当场结束：不然类名还挂着，点亮的底照画，字色却已经是没选中的，等动画播完底色才一下子没了。
// 亮不亮看状态所在那个元素身上的标记：原生勾选框、单选看 checked；别的看下面这几个属性和类名。
// 与主仓 static/neko-ui.js 的同名函数是同一份写法，两边一起改
const LIT_ATTRIBUTES = ['aria-pressed', 'aria-selected', 'aria-current', 'aria-checked']
const LIT_CLASSES = ['active', 'is-active', 'is-checked']

function isLitNow(node: Element): boolean {
  if (node instanceof HTMLInputElement && (node.type === 'checkbox' || node.type === 'radio')) return node.checked
  return (
    LIT_ATTRIBUTES.some((name) => {
      const value = node.getAttribute(name)
      return value !== null && value !== 'false'
    }) || LIT_CLASSES.some((name) => node.classList.contains(name))
  )
}

// 看着 node：亮过之后又不亮了，就调 end。开始时还没亮的（Vue 下一拍才把选中画上去）等它亮起来再算；
// 一直不亮的（主按钮这类没有选中状态的）什么都不做。返回停止看的函数
function watchUnlit(node: Element, end: () => void): () => void {
  if (typeof MutationObserver !== 'function') return () => {}
  let seenLit = isLitNow(node)
  const check = () => {
    if (isLitNow(node)) seenLit = true
    else if (seenLit) end()
  }
  const observer = new MutationObserver(check)
  observer.observe(node, { attributes: true, attributeFilter: ['class', ...LIT_ATTRIBUTES] })
  // checked 不是属性，上面看不到；单选被同组另一个顶掉时自己连 change 都不发，所以在整页上听
  const doc = node instanceof HTMLInputElement ? node.ownerDocument : null
  doc?.addEventListener('change', check, true)
  return () => {
    observer.disconnect()
    doc?.removeEventListener('change', check, true)
  }
}

// stateNode：状态记在哪个元素上。Element Plus 的开关、单选、分段把 is-checked / is-active 记在外层，点亮的却是里面那一层
function playMoment(el: Element | null | undefined, cls: string, stateNode: Element | null | undefined = el): void {
  if (!el?.classList || !el.isConnected || reducedMotion()) return
  const prev = cleanupByElement.get(el)
  if (prev) {
    prev()
    if (el instanceof HTMLElement) void el.offsetWidth
  }
  el.classList.add(cls)
  let ended = false
  let unwatch: (() => void) | null = null
  const done = () => {
    if (ended) return
    ended = true
    clearTimeout(timer)
    unwatch?.()
    el.classList.remove(cls)
    if (cleanupByElement.get(el) === done) cleanupByElement.delete(el)
  }
  const timer = setTimeout(done, FLASH_TIMEOUT_MS)
  cleanupByElement.set(el, done)
  // 只管「点亮」这一下；「取消」那一下（is-just-unlit，勾选框的肉垫抬起来）本来就是在不亮的时候播的
  if (cls === FLASH_CLASS && stateNode) unwatch = watchUnlit(stateNode, done)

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
            if (!wasOn && isOn) playMoment(inner, FLASH_CLASS, host)
            else if (allowOff && wasOn && !isOn) nkFlashOff(inner)
          })
        }
        return
      }
    },
    true,
  )
}
