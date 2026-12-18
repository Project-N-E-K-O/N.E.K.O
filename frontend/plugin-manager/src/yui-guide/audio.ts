import { DEFAULT_GUIDE_LOCALE, estimateSpeechDurationMs as estimateDuration, normalizeGuideLocale } from '../../../shared-yui-guide/narration'
import type { StartPayload } from './host'

const GUIDE_AUDIO_BASE_URL = '/static/assets/tutorial/guide-audio/'
const PLUGIN_DASHBOARD_DEFAULT_TOTAL_MS = 9000
const GUIDE_AUDIO_FILE_NAMES = {
  takeover_plugin_preview_dashboard: '有了它们，我不光能看.mp3',
  interrupt_resist_light_1: '喵！现在是人家的教学.mp3',
  interrupt_resist_light_2: '真是的，又在乱动鼠标.mp3',
  interrupt_resist_light_3: '最后警告一次喵！你要.mp3',
  interrupt_angry_exit: '人家已经忍你很久了！.mp3',
} as const

export type GuideVoiceKey = keyof typeof GUIDE_AUDIO_FILE_NAMES

export function estimateSpeechDurationMs(text: string) {
  return estimateDuration(text, 2400)
}

export function wait(ms: number) {
  return new Promise<void>((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

/** Keep playback, metadata promises and stop callbacks scoped to one runtime. */
export function createGuideAudio(getLocale: () => string) {
  let currentGuideAudio: HTMLAudioElement | null = null
  let currentGuideSpeechStop: (() => void) | null = null
  const guideAudioDurationCache = new Map<string, number>()
  const guideAudioDurationPromiseCache = new Map<string, Promise<number>>()

  function resolveGuideLocale() {
    try {
      return normalizeGuideLocale(getLocale())
    } catch (_) {}

    const candidates = [
      window.localStorage?.getItem('locale'),
      document.documentElement.lang,
      navigator.language,
    ]

    for (const candidate of candidates) {
      const value = String(candidate || '').trim()
      if (!value || value.toLowerCase() === 'auto') {
        continue
      }
      return normalizeGuideLocale(value)
    }

    return DEFAULT_GUIDE_LOCALE
  }

  function resolveGuideAudioSrc(voiceKey?: GuideVoiceKey, audioUrl?: string) {
    const normalizedAudioUrl = typeof audioUrl === 'string' ? audioUrl.trim() : ''
    if (normalizedAudioUrl) {
      return normalizedAudioUrl
    }

    if (!voiceKey) {
      return ''
    }

    const locale = resolveGuideLocale()
    const audioLocale = ['zh', 'en', 'ja', 'ko', 'ru'].includes(locale) ? locale : 'en'
    const fileName = GUIDE_AUDIO_FILE_NAMES[voiceKey]
    if (typeof fileName !== 'string') return ''
    return GUIDE_AUDIO_BASE_URL + audioLocale + '/' + encodeURIComponent(fileName)
  }

  function getGuideAudioDurationCacheKey(audioSrc: string) {
    const normalizedAudioSrc = typeof audioSrc === 'string' ? audioSrc.trim() : ''
    if (!normalizedAudioSrc) {
      return ''
    }

    try {
      return new URL(normalizedAudioSrc, window.location.href).href
    } catch (_) {
      return normalizedAudioSrc
    }
  }

  function cacheGuideAudioDuration(audioSrc: string, durationSeconds: number) {
    if (!Number.isFinite(durationSeconds) || durationSeconds <= 0) {
      return
    }
    const cacheKey = getGuideAudioDurationCacheKey(audioSrc)
    if (cacheKey) {
      guideAudioDurationCache.set(cacheKey, Math.round(durationSeconds * 1000))
    }
  }

  function playGuideAudioWithPromise(audioSrc: string, minimumDurationMs: number, startAtMs = 0) {
    const normalizedAudioSrc = typeof audioSrc === 'string' ? audioSrc.trim() : ''
    if (!normalizedAudioSrc) {
      return Promise.reject(new Error('missing_audio_src'))
    }

    return new Promise<void>((resolve, reject) => {
      let settled = false
      let playbackStarted = false
      let seekFallbackTimer: number | null = null
      const audio = new Audio()
      const initialTimeSeconds = Math.max(0, startAtMs / 1000)
      const cacheKey = getGuideAudioDurationCacheKey(normalizedAudioSrc)
      let resolveMetadataDuration: ((durationMs: number) => void) | null = null
      let metadataTimerId: number | null = null
      const maxWaitMs = Math.max(3000, minimumDurationMs) + 12000
      currentGuideAudio = audio
      if (cacheKey) {
        let metadataPromise: Promise<number>
        metadataPromise = new Promise<number>((resolveMetadata) => {
          resolveMetadataDuration = resolveMetadata
          metadataTimerId = window.setTimeout(() => {
            metadataTimerId = null
            resolveMetadata(0)
          }, 2500)
        }).finally(() => {
          if (guideAudioDurationPromiseCache.get(cacheKey) === metadataPromise) {
            guideAudioDurationPromiseCache.delete(cacheKey)
          }
        })
        guideAudioDurationPromiseCache.set(cacheKey, metadataPromise)
      }

      const finishMetadataDuration = (durationMs: number) => {
        if (metadataTimerId !== null) {
          window.clearTimeout(metadataTimerId)
          metadataTimerId = null
        }
        if (resolveMetadataDuration) {
          resolveMetadataDuration(durationMs)
          resolveMetadataDuration = null
        }
      }

      const finish = (success: boolean, error?: unknown) => {
        if (settled) {
          return
        }
        settled = true
        finishMetadataDuration(0)
        if (seekFallbackTimer !== null) {
          window.clearTimeout(seekFallbackTimer)
          seekFallbackTimer = null
        }
        window.clearTimeout(timerId)
        if (currentGuideAudio === audio) {
          currentGuideAudio = null
        }
        if (currentGuideSpeechStop === stop) {
          currentGuideSpeechStop = null
        }
        audio.onended = null
        audio.onerror = null
        audio.onloadedmetadata = null
        audio.onseeked = null
        if (success) {
          resolve()
          return
        }
        reject(error)
      }

      const timerId = window.setTimeout(() => {
        finish(true)
      }, maxWaitMs)

      const beginPlayback = () => {
        if (settled || playbackStarted) {
          return
        }
        playbackStarted = true
        try {
          const playback = audio.play()
          if (playback && typeof playback.then === 'function') {
            playback.catch((error: unknown) => finish(false, error))
          }
        } catch (error) {
          finish(false, error)
        }
      }

      audio.preload = 'auto'
      audio.onloadedmetadata = () => {
        const durationMs = Number.isFinite(audio.duration) && audio.duration > 0
          ? Math.round(audio.duration * 1000)
          : 0
        cacheGuideAudioDuration(normalizedAudioSrc, audio.duration)
        finishMetadataDuration(durationMs)
        if (settled) {
          return
        }
        if (initialTimeSeconds > 0) {
          const maxSeek = Number.isFinite(audio.duration) && audio.duration > 0
            ? Math.max(0, audio.duration - 0.05)
            : initialTimeSeconds
          const targetTime = Math.min(initialTimeSeconds, maxSeek)

          if (targetTime > 0.01) {
            audio.onseeked = () => {
              audio.onseeked = null
              if (seekFallbackTimer !== null) {
                window.clearTimeout(seekFallbackTimer)
                seekFallbackTimer = null
              }
              beginPlayback()
            }
            seekFallbackTimer = window.setTimeout(() => {
              seekFallbackTimer = null
              audio.onseeked = null
              beginPlayback()
            }, 250)

            try {
              audio.currentTime = targetTime
            } catch (_) {
              if (seekFallbackTimer !== null) {
                window.clearTimeout(seekFallbackTimer)
                seekFallbackTimer = null
              }
              audio.onseeked = null
              beginPlayback()
              return
            }

            if (Math.abs(audio.currentTime - targetTime) <= 0.01) {
              if (seekFallbackTimer !== null) {
                window.clearTimeout(seekFallbackTimer)
                seekFallbackTimer = null
              }
              audio.onseeked = null
              beginPlayback()
            }
            return
          }

          try {
            audio.currentTime = 0
          } catch (_) {}
        }
        beginPlayback()
      }
      audio.onended = () => finish(true)
      audio.onerror = () => finish(false, new Error('guide_audio_error'))
      const stop = () => {
        try {
          audio.pause()
          audio.currentTime = 0
        } catch (_) {}
        finish(true)
      }
      currentGuideSpeechStop = stop

      try {
        audio.src = normalizedAudioSrc
        audio.load()
      } catch (error) {
        finish(false, error)
      }
    })
  }

  function loadGuideAudioDurationMs(audioSrc: string, fallbackDurationMs: number): Promise<number> {
    const normalizedAudioSrc = typeof audioSrc === 'string' ? audioSrc.trim() : ''
    if (!normalizedAudioSrc) {
      return Promise.resolve(fallbackDurationMs)
    }

    const cacheKey = getGuideAudioDurationCacheKey(normalizedAudioSrc)
    const cachedDurationMs = cacheKey ? guideAudioDurationCache.get(cacheKey) : null
    if (Number.isFinite(cachedDurationMs) && (cachedDurationMs as number) > 0) {
      return Promise.resolve(cachedDurationMs as number)
    }

    const pendingDurationPromise = cacheKey ? guideAudioDurationPromiseCache.get(cacheKey) : null
    if (pendingDurationPromise) {
      return pendingDurationPromise.then((durationMs): number | Promise<number> => {
        if (Number.isFinite(durationMs) && durationMs > 0) {
          return durationMs
        }
        return loadGuideAudioDurationMs(normalizedAudioSrc, fallbackDurationMs)
      })
    }

    const currentAudioCacheKey = currentGuideAudio
      ? getGuideAudioDurationCacheKey(currentGuideAudio.currentSrc || currentGuideAudio.src || '')
      : ''
    if (
      currentGuideAudio
      && cacheKey
      && currentAudioCacheKey === cacheKey
      && Number.isFinite(currentGuideAudio.duration)
      && currentGuideAudio.duration > 0
    ) {
      const durationMs = Math.round(currentGuideAudio.duration * 1000)
      guideAudioDurationCache.set(cacheKey, durationMs)
      return Promise.resolve(durationMs)
    }

    return new Promise<number>((resolve) => {
      let settled = false
      const audio = new Audio()
      const finish = (durationMs?: number) => {
        if (settled) {
          return
        }
        settled = true
        window.clearTimeout(timerId)
        audio.onloadedmetadata = null
        audio.onerror = null
        try {
          audio.pause()
          audio.removeAttribute('src')
          audio.load()
        } catch (_) {}
        resolve(Number.isFinite(durationMs) && (durationMs as number) > 0
          ? Math.round(durationMs as number)
          : fallbackDurationMs)
      }

      const timerId = window.setTimeout(() => finish(), 2500)
      audio.preload = 'metadata'
      audio.onloadedmetadata = () => {
        const durationMs = Number.isFinite(audio.duration) && audio.duration > 0
          ? audio.duration * 1000
          : 0
        if (cacheKey && durationMs > 0) {
          guideAudioDurationCache.set(cacheKey, Math.round(durationMs))
        }
        finish(durationMs)
      }
      audio.onerror = () => finish()

      try {
        audio.src = normalizedAudioSrc
        audio.load()
      } catch (_) {
        finish()
      }
    })
  }

  function speakTextWithPromise(
    text: string,
    options?: {
      voiceKey?: GuideVoiceKey
      audioUrl?: string
      startAtMs?: number
    },
  ): Promise<void> {
    const content = typeof text === 'string' ? text.trim() : ''
    if (!content) {
      return Promise.resolve()
    }

    const minDurationMs = estimateSpeechDurationMs(content)
    const localAudioSrc = resolveGuideAudioSrc(options?.voiceKey, options?.audioUrl)
    const startAtMs = Number.isFinite(options?.startAtMs) ? Math.max(0, Math.round(options?.startAtMs as number)) : 0
    if (localAudioSrc) {
      return playGuideAudioWithPromise(localAudioSrc, minDurationMs, startAtMs).catch(() => {
        return wait(minDurationMs)
      })
    }

    return wait(minDurationMs)
  }

  function stopCurrentGuideSpeech() {
    const stop = currentGuideSpeechStop
    currentGuideSpeechStop = null
    if (!stop) {
      return
    }
    try {
      stop()
    } catch (_) {}
  }

  async function resolveNarrationDurationMs(payload: StartPayload) {
    if (Number.isFinite(payload.narrationDurationMs)) {
      return Math.min(Math.max(0, Math.round(payload.narrationDurationMs as number)), 24000)
    }

    const fallbackDurationMs = PLUGIN_DASHBOARD_DEFAULT_TOTAL_MS
    const localAudioSrc = resolveGuideAudioSrc(payload.voiceKey, payload.audioUrl)
    if (!localAudioSrc) {
      return fallbackDurationMs
    }

    return loadGuideAudioDurationMs(localAudioSrc, fallbackDurationMs)
  }

  return {
    get currentAudio() { return currentGuideAudio },
    get active() { return !!(currentGuideAudio || currentGuideSpeechStop) },
    resolveGuideLocale,
    resolveNarrationDurationMs,
    speak: speakTextWithPromise,
    stop: stopCurrentGuideSpeech,
  }
}
