<template>
  <!-- What a familiar that waits for the user asks, beside it on the canvas. Answered here only where it is
       a yes or no, or an approval for this once; anything else is answered where all of it is shown. -->
  <div
    class="colony-ask" role="group" :aria-label="t('power.colony.askLabel', { name })" :data-ask-bubble="ask.id ?? ''" :data-shape="shape"
    @pointerdown.stop @click.stop
  >
    <div class="who">
      <span class="role">{{ t('power.colony.asksYou', { name }) }}</span>
      <span v-if="project" class="for">{{ t('power.colony.forProject', { project }) }}</span>
    </div>
    <p class="q" :title="whole" data-testid="bubble-asked">{{ line }}</p>
    <!-- The folder a command is to be run in, where it names one: part of what is approved, and never cut short. -->
    <p v-if="cwd" class="cwd" data-testid="bubble-cwd">{{ t('power.ask.facts.cwd') }} {{ cwd }}</p>
    <div class="actions">
      <button v-if="quick" type="button" class="link" data-testid="bubble-more" @click="emit('more')">{{ t('power.colony.more') }}</button>
      <template v-if="shape === 'permission'">
        <el-button
          v-for="option in quickChoices" :key="option" size="small" :type="option === 'deny' ? 'default' : 'primary'"
          :disabled="held" :data-choice="option" @click="give({ choice: option })"
        >{{ choiceLabel(ask, option, t, te) }}</el-button>
      </template>
      <template v-else-if="shape === 'confirmation' && quick">
        <el-button size="small" :disabled="held" data-confirm="no" @click="give(confirmation(false, ''))">{{ t('power.ask.confirm.no') }}</el-button>
        <el-button size="small" type="primary" :disabled="held" data-confirm="yes" @click="give(confirmation(true, ''))">{{ t('power.ask.confirm.yes') }}</el-button>
      </template>
      <!-- Not approved from here (or not a yes or no): read and answered in full. Saying no to an approval stays here. -->
      <el-button v-if="!quick" size="small" type="primary" data-testid="bubble-answer" @click="emit('more')">{{ t('power.colony.answer') }}</el-button>
    </div>
    <p v-if="error" class="error" role="alert" data-testid="bubble-error">{{ error }}</p>
    <i class="tail" :class="`tail--${side ?? 'right'}`" aria-hidden="true" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BoardAsk } from '@/api/console'
import {
  askLines, askOptions, askShape, askSummary, askWhole, blocksBubbleQuickApprove, choiceLabel, confirmation, isPlanApprovalAsk, useTookPlace,
} from '../ask'
import type { GivenAnswer } from '../ask'

/**
 * Answered in the bubble: an approval for this once or not, and a yes or no. Approving for good or
 * for all of a commission, picking among options, answering in words: "answer" (or "more" beside
 * the quick ones) opens the whole question where all of it is shown.
 */
const props = defineProps<{ ask: BoardAsk; name: string; project?: string | null; busy: string; error: string; place?: string | null; side?: 'left' | 'right' | 'below' | 'above' }>()
const emit = defineEmits<{ answer: [given: GivenAnswer]; more: [] }>()
const { t, te } = useI18n()

// Saying no first, the approval last: the lit button at the end, as in every dialog.
const QUICK_CHOICES = ['deny', 'once']
// Shown inside another page's frame (the console is its own window; nothing of the app frames it):
// approving takes the whole question, so one click lured onto the frame approves nothing.
const framed = (() => {
  try {
    return window.self !== window.top
  } catch {
    return true
  }
})()
const shape = computed(() => askShape(props.ask))
const planApproval = computed(() => isPlanApprovalAsk(props.ask) || (typeof props.ask.plan_text === 'string' && props.ask.plan_text.trim().length > 0))
// What must be read in full first (persisted schedules, changes to her own settings with
// warnings, a plan) is never approved from here; saying no is.
const quickChoices = computed(() => {
  const offered = askOptions(props.ask)
  const blocked = blocksBubbleQuickApprove(props.ask) || planApproval.value || framed
  return QUICK_CHOICES.filter(option => offered.includes(option) && !(blocked && option !== 'deny'))
})
/** Whether it is answered here: an approval that may be given for this once, or a plain yes or no. */
const quick = computed(() => (shape.value === 'permission' && quickChoices.value.includes('once')) || (shape.value === 'confirmation' && !planApproval.value && !framed))
const line = computed(() => askSummary(props.ask, t, te, 120))
const whole = computed(() => askWhole(props.ask)?.text ?? askLines(props.ask, t, te).join('\n'))
const cwd = computed(() => (shape.value === 'permission' && typeof props.ask.detail?.cwd === 'string' ? props.ask.detail.cwd.trim() : ''))

// Another question took this one's place a moment ago: its buttons wait, so a press meant for
// the last one does not answer this.
const tookPlace = useTookPlace()
const settling = ref(false)
let settled: ReturnType<typeof setTimeout> | null = null
function holdBack(ms: number) {
  if (settled) clearTimeout(settled)
  settled = null
  settling.value = ms > 0
  if (ms > 0) settled = setTimeout(() => { settling.value = false }, ms)
}
holdBack(tookPlace(props.place, props.ask.id))
// The same bubble shows another question (the user picked another that waits, or this one asks
// something else): held back as one that changed where it stood.
watch(() => `${props.place ?? ''}|${props.ask.id ?? ''}`, () => holdBack(tookPlace(props.place, props.ask.id, true)))
onBeforeUnmount(() => { if (settled) clearTimeout(settled) })
const held = computed(() => props.busy !== '' || settling.value)

function give(given: GivenAnswer) {
  if (!held.value) emit('answer', given)
}
</script>

<style scoped>
.colony-ask {
  /* 280px; up to 320 where its buttons need more to stay on one line. The words above them do not count (below). */
  position: relative; box-sizing: border-box; width: max-content; min-width: min(280px, var(--cc-room, 280px)); max-width: min(320px, var(--cc-room, 280px)); padding: var(--nk-s-4) var(--nk-s-4) var(--nk-s-3);
  border-radius: var(--nk-r-card); border: 1px solid var(--nk-card-edge);
  background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-2), var(--nk-lit-glow);
  animation: nk-panel-reveal var(--nk-t-base) var(--nk-ease) backwards;
}
.who, .q, .cwd, .error { box-sizing: border-box; width: 0; min-width: 100%; }
.who { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px var(--nk-s-2); }
.role { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.for { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.q { margin: var(--nk-s-2) 0 0; color: var(--nk-ink); font-size: var(--nk-fs-md); line-height: 1.6; overflow-wrap: anywhere; }
.cwd { margin: var(--nk-s-1) 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: 0; font-family: var(--nk-font-mono); overflow-wrap: anywhere; }
.actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: var(--nk-s-2); margin-top: var(--nk-s-3); }
.actions .el-button + .el-button { margin-left: 0; }
.link {
  margin-right: auto; padding: 2px 0; border: 0; background: none; cursor: pointer;
  color: var(--nk-primary-ink); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track);
}
.link:hover { text-decoration: underline; }
.link:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: 2px; border-radius: var(--nk-r-row); }
.error { margin: var(--nk-s-2) 0 0; color: var(--nk-danger); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.tail {
  position: absolute; top: var(--cc-tail-y, 40px); width: 14px; height: 14px;
  background: var(--nk-surface-solid); border: 0 solid var(--nk-card-edge);
}
/* Which side of the familiar it hangs on is set by the canvas (`data-side` on its frame). */
.tail--right { left: -8px; border-left-width: 1px; border-bottom-width: 1px; transform: translateY(-50%) rotate(45deg); }
.tail--left { right: -8px; border-top-width: 1px; border-right-width: 1px; transform: translateY(-50%) rotate(45deg); }
.tail--below { top: -8px; left: var(--cc-tail-x, 40px); border-top-width: 1px; border-left-width: 1px; transform: translateX(-50%) rotate(45deg); }
.tail--above { top: auto; bottom: -8px; left: var(--cc-tail-x, 40px); border-bottom-width: 1px; border-right-width: 1px; transform: translateX(-50%) rotate(45deg); }
@media (prefers-reduced-motion: reduce) { .colony-ask { animation: none; } }
</style>
