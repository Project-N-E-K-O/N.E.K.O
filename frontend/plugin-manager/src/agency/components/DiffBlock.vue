<template>
  <div class="nk-diff" data-testid="step-diff">
    <template v-for="(line, index) in shown" :key="index">
      <div v-if="line.kind === 'gap'" class="nk-diff__gap">{{ line.text }}</div>
      <div v-else class="nk-diff__line" :class="{ 'nk-diff__line--add': line.kind === 'add', 'nk-diff__line--del': line.kind === 'del' }">
        <span class="nk-diff__no">{{ line.no }}</span>
        <span class="nk-diff__sign">{{ line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : '' }}</span>
        <span>{{ line.text }}</span>
      </div>
    </template>
    <button v-if="left > 0" type="button" class="more" @click="all = true">{{ n('step.moreChanges', left) }}</button>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { changesOf, onlyChanged } from '../journal/changes'
import { useWords } from '../words'

/** The changes of one file: nine lines of what was changed; the rest where it is asked for. */
const props = defineProps<{ patch: string }>()
const { n } = useWords()
const SHOWN = 9
const all = ref(false)
const lines = computed(() => changesOf(props.patch))
const changed = computed(() => onlyChanged(lines.value))
// All of it where it is short; else what was changed only.
const shown = computed(() => (all.value || lines.value.length <= SHOWN ? lines.value : changed.value.slice(0, SHOWN)))
const left = computed(() => (all.value || lines.value.length <= SHOWN ? 0 : changed.value.length - Math.min(SHOWN, changed.value.length)))
</script>

<style scoped>
.nk-diff { padding: 4px 0; }
.more { display: block; width: 100%; padding: 2px 14px 2px 56px; border: 0; background: none; cursor: pointer; text-align: start; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.more:hover { color: var(--nk-hover-ink); }
</style>
