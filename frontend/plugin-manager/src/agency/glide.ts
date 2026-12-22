import { motionSuppressed } from '@/motion/runtime'

/** Goes from the height it had to the one it has now, with `more` on the way. */
export type Glide = (timing: KeyframeAnimationOptions, more?: Keyframe) => void

/**
 * Takes the height of something in a conversation, or below it, before it is drawn anew; what is returned is called
 * after that. To be measured it has its new height for a moment: where there is less to scroll then, the browser moves
 * the conversation up, which afterwards looks like the user's doing. So it is put back where it stood; not up,
 * where it went along with something that was drawn meanwhile.
 */
export function glideOf(el: HTMLElement): Glide {
  const from = el.offsetHeight
  const talk = el.closest('.session__talk')?.querySelector('.stream__scroll')
  const top = talk?.scrollTop ?? 0
  return (timing, more = {}) => {
    const to = el.offsetHeight
    if (from && Math.abs(to - from) >= 2 && !motionSuppressed()) el.animate?.([{ height: `${from}px`, ...more }, { height: `${to}px`, ...more }], timing)
    if (talk && talk.scrollTop < top) talk.scrollTop = top
  }
}
