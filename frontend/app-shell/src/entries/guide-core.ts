// Classic tutorial pages do not all load pet-shell. Keep this IIFE independent
// of both shell registration and the optional dashboard UI and audio resources.
export { GUIDE_EVENTS } from '../../../shared-yui-guide/protocol'
export {
  createInterruptShakeMotion,
  getInterruptShakePoint,
  trackInterruptShakeMotion,
} from '../../../shared-yui-guide/gesture'
export {
  ANGRY_EXIT_LINE,
  RESISTANCE_LINES,
  RESISTANCE_TEXT_KEYS,
  RESISTANCE_VOICE_KEYS,
  estimateSpeechDurationMs,
  narrationResumeOffsetMs,
  normalizeGuideLocale,
} from '../../../shared-yui-guide/narration'
