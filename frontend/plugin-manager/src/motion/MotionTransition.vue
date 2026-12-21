<template>
  <Transition
    :mode="mode"
    :css="false"
    @enter="enter"
    @leave="leave"
    @leave-cancelled="leaveCancelled"
  >
    <slot />
  </Transition>
</template>

<script setup lang="ts">
import { cancelMotion, pinInScrollport, playFrames, playMotion, releasePin } from './runtime'
import { sideSwapMotion, type MotionPreset } from './policy'

/** In `default` mode the next view enters while the previous one crossfades
 * out above its original box, so navigation never waits on an exit. The
 * transition must stay mounted (key its child, not this component), otherwise
 * Vue skips both hooks. An interrupted entrance is left running so the
 * following exit starts from the frame that is on screen. */
const props = withDefaults(defineProps<{
  mode?: 'in-out' | 'out-in' | 'default'
  preset?: MotionPreset
  /** Set for one tab's page giving way to another (-1 the new tab is to the left, 1 to the right):
   * a side swap instead of the preset (policy.ts `SIDE_SWAP`). */
  side?: number | null
}>(), {
  mode: 'default',
  preset: 'page',
  side: null,
})

function enter(element: Element, done: () => void) {
  // A view kept alive (KeepAlive) comes back as it left: pinned in place and inert.
  const node = element as HTMLElement
  if (node.inert) {
    releasePin(node)
    node.inert = false
  }
  if (props.side !== null) {
    const { frames, timing } = sideSwapMotion(false, props.side)
    playFrames(element as HTMLElement, frames, timing, done)
    return
  }
  playMotion(element as HTMLElement, { preset: props.preset, done })
}

function leave(element: Element, done: () => void) {
  const node = element as HTMLElement
  if (props.mode === 'default') pinInScrollport(node)
  node.inert = true
  if (props.side !== null) {
    const { frames, timing } = sideSwapMotion(true, props.side)
    // Still coming in (a quick switch back): fade from where it is now, its shift kept, never
    // flashing to full first.
    if (typeof node.getAnimations === 'function' && node.getAnimations().length > 0) {
      const now = getComputedStyle(node)
      const transform = now.transform && now.transform !== 'none' ? now.transform : 'none'
      frames.splice(0, frames.length, { opacity: now.opacity, transform }, { opacity: 0, transform })
    }
    playFrames(node, frames, timing, done)
    return
  }
  playMotion(node, { preset: props.preset, leaving: true, done })
}

function leaveCancelled(element: Element) {
  const node = element as HTMLElement
  cancelMotion(node)
  releasePin(node)
  node.inert = false
}
</script>
