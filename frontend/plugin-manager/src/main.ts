import 'virtual:neko-ui-core.css'
import './assets/main.css'

import { createApp, watch } from 'vue'
import { createPinia } from 'pinia'
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/message-box/style/css'
import App from './App.vue'
import { initDarkMode } from './composables/useDarkMode'
import { initNkInteractionFlash } from './motion/nkFlash'
import { i18n, initializeLocale } from './i18n'
import router from './router'
import { useConnectionStore } from './stores/connection'
import { initPowerDeepLinkBridge } from './powerDeepLink'
import { initTutorialBootstrap } from './tutorialBootstrap'
import { initScrollHoverGuard } from './utils/scrollHoverGuard'
import { comeWhenAsked } from './utils/windowFront'

initDarkMode()
const localeStartup = initializeLocale()
const tutorialStartup = initTutorialBootstrap()

function initNativeDragGuard() {
  const handleDragStart = (event: DragEvent) => {
    const rawTarget = event.target
    let target: Element | null = null
    if (rawTarget instanceof Element) {
      target = rawTarget
    } else if (rawTarget instanceof Node) {
      target = rawTarget.parentElement
    }

    if (
      target instanceof HTMLAnchorElement
      || target instanceof HTMLImageElement
      || target?.closest('a[href], img')
    ) {
      event.preventDefault()
    }
  }

  document.addEventListener('dragstart', handleDragStart, true)
}

initNativeDragGuard()
initScrollHoverGuard()
initNkInteractionFlash()
initPowerDeepLinkBridge(router)
comeWhenAsked()

// Router failures only notify current waiters. The tutorial can delay mounting
// until after the initial route has failed, so subscribe before installing it.
const initialNavigation = router.isReady().catch(() => undefined)
const app = createApp(App, { initialNavigation })

const pinia = createPinia()
app.use(pinia)

app.use(router)

app.use(i18n)

function mountApp() {
  app.mount('#app')
  // Floating scrollbars, the same code as static/neko-ui.js. Native scrollbars are hidden from
  // the first paint (index.html marks <html data-nk-scrollbar="float">, the rules come with
  // the core styles); this draws the thin thumbs, after mount to keep the bootstrap small.
  // The same chunk scrolls text cut off by an ellipsis into view while its row is hovered.
  // If that chunk never arrives, give the page its native scrollbars back: the float scope
  // would otherwise keep them hidden with nothing drawn in their place.
  void import('virtual:neko-floatbar.js').catch(error => {
    console.warn('Could not load the floating scrollbars', error)
    document.documentElement.setAttribute('data-nk-scrollbar', 'native')
  })
  // Icon motion (the 「图标动效」 section of neko-ui.css): an icon only moves the moment a control
  // it sits in is hovered, focused or pressed, so its styles wait for the first pointer move or
  // key press instead of riding on the first screen. Icons at rest look the same without them.
  // Not pointerover: the browser also sends that by itself when the page is laid out under a
  // pointer nobody moved. A touch may come without a move, hence pointerdown.
  const iconMotionTriggers = ['pointermove', 'pointerdown', 'keydown'] as const
  const loadIconMotion = () => {
    for (const type of iconMotionTriggers) window.removeEventListener(type, loadIconMotion, true)
    void import('virtual:neko-ui-icon-motion.css').catch(error => {
      console.warn('Could not load the icon motion', error)
    })
  }
  for (const type of iconMotionTriggers) {
    window.addEventListener(type, loadIconMotion, { capture: true, passive: true })
  }
  // Former language switching reloaded the whole page. Refresh localized
  // plugin metadata on a committed locale only, without resetting user work.
  let initialLocalePending = Boolean(localeStartup)
  if (localeStartup) void localeStartup.finally(() => { initialLocalePending = false })
  watch(i18n.global.locale, () => {
    if (initialLocalePending) return
    void import('./stores/plugin')
      .then(({ usePluginStore }) => usePluginStore().refreshLoadedPluginData())
      .catch(error => console.warn('Could not refresh localized plugin metadata', error))
  })
  const connectionStore = useConnectionStore()
  connectionStore.startHealthCheck()
  window.addEventListener('beforeunload', () => connectionStore.stopHealthCheck())
}

// Opener handoffs preactivate the tutorial overlay before the app becomes
// interactive; ordinary tabs do not load the tutorial graph. The cap keeps a
// slow or missing optional chunk from stranding the boot shell.
const TUTORIAL_MOUNT_WAIT_MS = 1500
if (tutorialStartup) {
  void Promise.race([
    tutorialStartup.catch(console.warn),
    new Promise(resolve => setTimeout(resolve, TUTORIAL_MOUNT_WAIT_MS)),
  ]).then(mountApp)
} else {
  mountApp()
}
