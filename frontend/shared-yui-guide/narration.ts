// The spoken fallback text and voice keys must stay aligned across hosts.
export const RESISTANCE_LINES = Object.freeze([
  '喵！现在是人家的教学时间，不可以乱动鼠标和键盘啦！乖乖看着人家，好不好嘛？',
  '真是的，又在乱动鼠标和键盘！再不听话的话，人家可真的要生气了喵！',
  '最后警告一次喵！你要是再乱动一下，人家就直接退出新手教程，不教你了！',
] as const)
export const RESISTANCE_VOICE_KEYS = Object.freeze([
  'interrupt_resist_light_1',
  'interrupt_resist_light_2',
  'interrupt_resist_light_3',
] as const)
export const ANGRY_EXIT_LINE = '人家已经忍你很久了！既然你就是不肯乖乖听话，那新手教程到此结束，接下来你自己慢慢研究吧，哼！'
export const RESISTANCE_TEXT_KEYS = Object.freeze([
  'tutorial.yuiGuide.lines.interruptResistLight1',
  'tutorial.yuiGuide.lines.interruptResistLight2',
  'tutorial.yuiGuide.lines.interruptResistLight3',
] as const)

export const DEFAULT_GUIDE_LOCALE = 'zh'
const NARRATION_RESUME_BACKTRACK_MS = 320
const NARRATION_RESUME_MIN_REMAINING_MS = 1400

export function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, value))
}

export function normalizeGuideLocale(locale?: string) {
  const current = String(locale || '').trim().toLowerCase()
  if (!current || current === 'auto') {
    return DEFAULT_GUIDE_LOCALE
  }

  if (current.startsWith('ja')) return 'ja'
  if (current.startsWith('en')) return 'en'
  if (current.startsWith('ko')) return 'ko'
  if (current.startsWith('ru')) return 'ru'
  if (current.startsWith('es')) return 'es'
  if (current.startsWith('pt')) return 'pt'
  if (current.startsWith('zh')) return 'zh'
  return DEFAULT_GUIDE_LOCALE
}

// Home and the dashboard have different minimum durations, including when
// an audio clip is missing. Both use the UTF-16 length of the original string.
export function estimateSpeechDurationMs(text: string, minimumMs: number) {
  const message = typeof text === 'string' ? text.trim() : ''
  return message ? clamp(Math.round(message.length * 280), minimumMs, 24000) : 0
}

export function narrationResumeOffsetMs(currentTimeMs: number, durationMs: number) {
  if (!Number.isFinite(currentTimeMs)) return 0
  const offset = Math.max(0, Math.round(currentTimeMs))
  const duration = Number.isFinite(durationMs) ? Math.round(durationMs) : 0
  const limit = duration > 0 ? Math.max(0, duration - NARRATION_RESUME_MIN_REMAINING_MS) : offset
  return clamp(offset - NARRATION_RESUME_BACKTRACK_MS, 0, limit)
}
