import type { GuideVoiceKey } from './audio'

export interface DashboardGuideHost {
  getLocale: () => string
  translate: (key: string) => string
  openerOrigin: string
  allowedOpenerOrigins: string
  assets: {
    leftCatEarUrl: string
    rightCatEarUrl: string
    catPawUrl: string
    defaultGhostCursorUrl: string
    clickGhostCursorUrl: string
  }
}

export type DesktopTutorialSkipPayload = {
  sessionId?: string
  reason?: string
  source?: string
  detail?: Record<string, unknown>
}

declare global {
  interface Window {
    nekoYuiGuideDesktopBridge?: {
      requestTutorialSkip?: (payload?: DesktopTutorialSkipPayload) => Promise<boolean> | boolean
      requestTutorialInterrupt?: (payload?: DesktopTutorialSkipPayload) => Promise<boolean> | boolean
    }
  }
}

export type StartPayload = {
  line?: string
  voiceKey?: GuideVoiceKey
  audioUrl?: string
  closeOnDone?: boolean
  interruptCount?: number
  narrationDurationMs?: number
  narrationStartedAtMs?: number
  skipButtonScreenRect?: ScreenRect | null
  platformCapabilities?: HomeTutorialPlatformCapabilities | null
}

export type ScreenRect = {
  left: number
  top: number
  right: number
  bottom: number
  coordinateSpace?: string
  platform?: 'windows' | 'macos' | 'linux' | 'web' | string
  devicePixelRatio?: number
  hitPadding?: number
  forwardingTolerance?: number
  pointerProfile?: string
}

type HomeTutorialPlatformCapabilities = {
  version?: number
  platform?: 'windows' | 'macos' | 'linux' | 'web' | string
  windowBoundsSource?: string
  supportsExternalChat?: boolean
  supportsSystemTrayHint?: boolean
  supportsPluginDashboardWindow?: boolean
  pointerProfile?: string
  preferredSkipHitPadding?: number
}
