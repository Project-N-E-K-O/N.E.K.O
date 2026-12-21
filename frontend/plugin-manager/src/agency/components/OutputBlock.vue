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
import { computed, inject, ref } from 'vue'
import CodeBlock from './CodeBlock.vue'
import { getWhole } from '../journal/client'
import type { FullRef } from '../journal/types'
import { SESSION } from '../here'
import { useWords } from '../words'

/** A preview of something long, and the rest of it where it is asked for: read a stretch at a time. `full` only of what is
 * finished: it stays as it was read. `plain`: words, not code. */
const props = withDefaults(defineProps<{ text: string; full?: FullRef | null; lang?: string; wrap?: boolean; plain?: boolean }>(), { full: null, lang: '', wrap: false, plain: false })
const { t } = useWords()
const session = inject(SESSION, '')
const whole = ref<string | null>(null)
const next = ref<number | null>(null)
const reading = ref(false)
const failed = ref(false)
const shown = computed(() => whole.value ?? props.text)

async function read() {
  if (!session || !props.full || reading.value) return
  reading.value = true
  failed.value = false
  try {
    const answer = await getWhole(session, props.full, whole.value === null ? 0 : next.value ?? 0)
    whole.value = (whole.value ?? '') + answer.text
    next.value = answer.next
  } catch {
    failed.value = true
  } finally {
    reading.value = false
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
