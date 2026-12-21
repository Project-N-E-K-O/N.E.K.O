<template>
  <div v-if="plain" class="words nk-selectable">
    <p>{{ shown }}</p>
    <button v-if="full && (whole === null || next !== null)" type="button" class="textlink" :disabled="reading" data-testid="read-whole" @click="read">{{ t(reading ? 'step.reading' : whole === null ? 'step.readWhole' : 'step.readOn') }}</button>
    <span v-if="failed" class="words__lost" role="status">{{ t('step.unreadable') }}</span>
  </div>
  <CodeBlock v-else :text="shown" :lang="lang" :wrap="wrap" :max="whole === null ? 0 : 420" data-testid="step-output">
    <p v-if="full || failed" class="nk-code__foot">
      <button v-if="full && whole === null" type="button" class="textlink" :disabled="reading" data-testid="read-whole" @click="read">{{ reading ? t('step.reading') : t('step.readWhole') }}</button>
      <button v-else-if="next !== null" type="button" class="textlink" :disabled="reading" @click="read">{{ reading ? t('step.reading') : t('step.readOn') }}</button>
      <span v-if="failed" role="status">{{ t('step.unreadable') }}</span>
    </p>
  </CodeBlock>
</template>

<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import CodeBlock from './CodeBlock.vue'
import { getWhole } from '../journal/client'
import type { FullRef } from '../journal/types'
import { SESSION } from '../here'
import { useWords } from '../words'

/** A preview of something long, and the rest of it where it is asked for: read a stretch at a time. `plain`: words, not code. */
const props = withDefaults(defineProps<{ text: string; full?: FullRef | null; lang?: string; wrap?: boolean; plain?: boolean }>(), { full: null, lang: '', wrap: false, plain: false })
const { t } = useWords()
const session = inject(SESSION, '')
const whole = ref<string | null>(null)
const next = ref<number | null>(null)
const reading = ref(false)
const failed = ref(false)
const shown = computed(() => whole.value ?? props.text)

let turn = 0
function letGo() {
  turn += 1
  whole.value = null
  next.value = null
  failed.value = false
  reading.value = false
}
watch(() => props.full && `${props.full.commission}:${props.full.seq}:${props.full.field}`, letGo)
/** It goes on while it is looked at: what was read to its end goes on with it. Null where the two do not meet. */
function joined(read: string, now: string): string | null {
  if (read.includes(now)) return read
  for (let at = Math.max(0, read.length - now.length); at < read.length; at += 1) if (now.startsWith(read.slice(at))) return read.slice(0, at) + now
  return null
}
const more = () => (whole.value === null || next.value !== null ? whole.value : joined(whole.value, props.text))
watch(() => props.text, () => {
  if (whole.value === null) return
  const now = more()
  if (now === null) letGo()
  else whole.value = now
})
async function read() {
  if (!session || !props.full || reading.value) return
  const mine = turn
  reading.value = true
  failed.value = false
  try {
    const answer = await getWhole(session, props.full, whole.value === null ? 0 : next.value ?? 0)
    if (mine !== turn) return
    whole.value = (whole.value ?? '') + answer.text
    next.value = answer.next
    // With what was written while it was on its way. A preview may be worded otherwise: what was asked for is shown all the same.
    whole.value = more() ?? whole.value
  } catch {
    if (mine === turn) failed.value = true
  } finally {
    if (mine === turn) reading.value = false
  }
}
</script>

<style scoped>
.words { color: var(--nk-ink-2); font: var(--nk-type-hint); line-height: 1.7; letter-spacing: var(--nk-type-hint-track); }
.words p { margin: 0; max-height: 420px; overflow-y: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
.words .textlink, .words__lost { font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.words__lost { margin-inline-start: 12px; color: var(--nk-ink-3); }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.textlink:hover { text-decoration: underline; text-underline-offset: 3px; }
.textlink:disabled { cursor: default; color: var(--nk-ink-3); text-decoration: none; }
</style>
