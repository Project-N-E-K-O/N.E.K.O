import leftCatEarUrl from '../../../static/assets/tutorial/highlight/left-cat-ear.png'
import rightCatEarUrl from '../../../static/assets/tutorial/highlight/right-cat-ear.png'
import catPawUrl from '../../../static/assets/tutorial/highlight/cat-paw.png'
import defaultGhostCursorUrl from '../../../static/assets/tutorial/ghost-cursor/default-ghost-cursor.png'
import clickGhostCursorUrl from '../../../static/assets/tutorial/ghost-cursor/click-ghost-cursor.png'
import { i18n, getLocale } from './i18n'
import router from './router'
import { acquireSidebarGuideReveal } from './composables/useSidebarRuntimeState'
import { GUIDE_EVENTS } from '../../shared-yui-guide/protocol'
import { wait } from './yui-guide/audio'
import type { StartPayload } from './yui-guide/host'
import { PluginDashboardLocalTutorialRunner, type StartPluginDashboardTutorialOptions } from './yui-guide/local'
import { DashboardGuideSession } from './yui-guide/session'

export type {
  GuideStepMotion as PluginDashboardLocalTutorialMotion,
  GuideStep as PluginDashboardLocalTutorialStep,
} from '../../shared-yui-guide/steps'

const {
  PLUGIN_DASHBOARD_HANDOFF_EVENT: START_EVENT,
  PLUGIN_DASHBOARD_DONE_EVENT: DONE_EVENT,
  PLUGIN_DASHBOARD_TERMINATE_EVENT: TERMINATE_EVENT,
  PLUGIN_DASHBOARD_NARRATION_FINISHED_EVENT: NARRATION_FINISHED_EVENT,
  PLUGIN_DASHBOARD_INTERRUPT_ACK_EVENT: INTERRUPT_ACK_EVENT,
  PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT,
  DESKTOP_PLUGIN_DASHBOARD_INTERRUPT_ACK_EVENT: DESKTOP_INTERRUPT_ACK_EVENT,
  DESKTOP_PLUGIN_DASHBOARD_NARRATION_FINISHED_EVENT: DESKTOP_NARRATION_FINISHED_EVENT,
  DESKTOP_PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT,
} = GUIDE_EVENTS

// Vue services and Vite assets stay on this side of the lazy import boundary.
export class PluginDashboardGuideRuntime extends DashboardGuideSession {
  constructor() {
    super({
      getLocale,
      translate: key => i18n.global.t(key),
      openerOrigin: import.meta.env.VITE_YUI_TUTORIAL_OPENER_ORIGIN || '',
      allowedOpenerOrigins: import.meta.env.VITE_YUI_TUTORIAL_ALLOWED_OPENER_ORIGINS || '',
      assets: { leftCatEarUrl, rightCatEarUrl, catPawUrl, defaultGhostCursorUrl, clickGhostCursorUrl },
    })
  }
}

async function navigate(route: string) {
  if (router.currentRoute.value.fullPath === route) return
  try {
    await router.push(route)
  } catch {
    // A route guard can keep the user on the current page. The runner still
    // checks whether the next target exists after Vue has updated its DOM.
  }
  await wait(80)
}

let activeLocalTutorialRunner: PluginDashboardLocalTutorialRunner | null = null
let pluginDashboardRuntimeInitialized = false

export function startPluginDashboardTutorial(options: StartPluginDashboardTutorialOptions): Promise<void> {
  activeLocalTutorialRunner?.cleanup()
  const runner = new PluginDashboardLocalTutorialRunner(new PluginDashboardGuideRuntime(), navigate)
  activeLocalTutorialRunner = runner
  return runner.start(options).finally(() => {
    if (activeLocalTutorialRunner === runner) {
      activeLocalTutorialRunner = null
    }
  })
}

export function initPluginDashboardYuiGuideRuntime(queuedEvents: Event[] = [], options: { preactivate?: boolean; acceptOpenerMessages?: boolean } = {}) {
  if (pluginDashboardRuntimeInitialized) {
    return
  }
  pluginDashboardRuntimeInitialized = true

  const runtime = new PluginDashboardGuideRuntime()
  let receivedStartMessage = false
  if (options.preactivate !== false) runtime.preactivatePendingOverlay()

  const handleDesktopInterruptAckEvent = (event: Event) => {
    runtime.handleDesktopInterruptAckEvent(event)
  }
  const handleDesktopNarrationFinishedEvent = (event: Event) => {
    runtime.handleDesktopNarrationFinishedEvent(event)
  }
  const handleDesktopSystemCursorTemporaryRevealEvent = (event: Event) => {
    runtime.handleDesktopSystemCursorTemporaryRevealEvent(event)
  }

  const handleRuntimeMessage = (event: MessageEvent) => {
    if (options.acceptOpenerMessages === false) return
    const data = event.data
    if (!data || typeof data !== 'object') {
      return
    }

    if (data.type === TERMINATE_EVENT && runtime.opener.accepts(event)) {
      const sessionId = typeof data.sessionId === 'string' ? data.sessionId : ''
      if (sessionId && runtime.activeSessionId && sessionId !== runtime.activeSessionId) {
        return
      }

      runtime.cleanup()
      if (data.closeWindow !== false) {
        try {
          window.close()
        } catch (_) {}
      }
      return
    }

    if (data.type === NARRATION_FINISHED_EVENT && runtime.opener.accepts(event)) {
      const sessionId = typeof data.sessionId === 'string' ? data.sessionId : ''
      if (sessionId) {
        runtime.markHomeNarrationFinished(sessionId)
      }
      return
    }

    if (data.type === SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT && runtime.opener.accepts(event)) {
      runtime.handleSystemCursorTemporaryRevealData(data)
      return
    }

    if (data.type === INTERRUPT_ACK_EVENT) {
      runtime.handleInterruptAckMessage(event)
      return
    }

    if (data.type !== START_EVENT || !runtime.opener.accepts(event)) {
      return
    }

    if (receivedStartMessage) {
      return
    }

    const sessionId = typeof data.sessionId === 'string' ? data.sessionId : ''
    if (!sessionId) {
      return
    }

    const startPayload = (data.payload || {}) as StartPayload

    activeLocalTutorialRunner?.cleanup()
    receivedStartMessage = true
    const releaseGuideReveal = acquireSidebarGuideReveal()
    runtime.run(sessionId, startPayload).catch(() => {
      if (!runtime.isCurrentRun(sessionId)) {
        return
      }
      runtime.notify(DONE_EVENT, sessionId)
      runtime.cleanup()
    }).finally(() => {
      receivedStartMessage = false
      releaseGuideReveal()
    })
  }

  const cleanupRuntimeListeners = () => {
    window.removeEventListener(DESKTOP_INTERRUPT_ACK_EVENT, handleDesktopInterruptAckEvent, true)
    window.removeEventListener(DESKTOP_NARRATION_FINISHED_EVENT, handleDesktopNarrationFinishedEvent, true)
    window.removeEventListener(DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT, handleDesktopSystemCursorTemporaryRevealEvent, true)
    window.removeEventListener('message', handleRuntimeMessage)
    window.removeEventListener('pagehide', handleRuntimePageHide, true)
    pluginDashboardRuntimeInitialized = false
  }
  const handleRuntimePageHide = () => {
    cleanupRuntimeListeners()
    activeLocalTutorialRunner?.cleanup()
    if (runtime.running || runtime.root) runtime.cleanup()
  }

  window.addEventListener(DESKTOP_INTERRUPT_ACK_EVENT, handleDesktopInterruptAckEvent, true)
  window.addEventListener(DESKTOP_NARRATION_FINISHED_EVENT, handleDesktopNarrationFinishedEvent, true)
  window.addEventListener(DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT, handleDesktopSystemCursorTemporaryRevealEvent, true)
  window.addEventListener('message', handleRuntimeMessage)
  window.addEventListener('pagehide', handleRuntimePageHide, true)
  for (const event of queuedEvents) {
    if (event.type === 'message') handleRuntimeMessage(event as MessageEvent)
    else if (event.type === DESKTOP_INTERRUPT_ACK_EVENT) handleDesktopInterruptAckEvent(event)
    else if (event.type === DESKTOP_NARRATION_FINISHED_EVENT) handleDesktopNarrationFinishedEvent(event)
    else if (event.type === DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT) handleDesktopSystemCursorTemporaryRevealEvent(event)
  }
}
