<template>
  <!-- How one file is in the end, read once it is scrolled to. -->
  <div ref="box" class="patch" :data-state="state">
    <p v-if="state === 'reading'" class="patch__said">{{ t('step.reading') }}</p>
    <p v-else-if="state === 'unread'" class="patch__said" role="status">{{ t('board.overview.unread') }}<button type="button" class="patch__again" @click="read">{{ t('board.usage.again') }}</button></p>
    <template v-else>
      <DiffBlock v-if="found?.patch" :patch="found.patch" :room="60" />
      <p v-if="said" class="patch__said">{{ said }}</p>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, shallowRef, useTemplateRef } from 'vue'
import { useWhenSeen } from '@/components/settings/useWhenSeen'
import type { CommissionFileDiff } from '@/api/console'
import DiffBlock from '../components/DiffBlock.vue'
import { useWords } from '../words'

/** `get`: the change of this file, whenever its turn comes. One that cannot be read says so, and keeps no other from being read. */
const props = defineProps<{ get: () => Promise<CommissionFileDiff> }>()
const { t } = useWords()
const box = useTemplateRef<HTMLElement>('box')
const state = ref<'reading' | 'unread' | 'read'>('reading')
const found = shallowRef<CommissionFileDiff | null>(null)
async function read() {
  state.value = 'reading'
  try {
    found.value = await props.get()
    state.value = 'read'
  } catch {
    state.value = 'unread'
  }
}
useWhenSeen(() => box.value, () => void read())
/** What the host kept of a large change is not all of it, and not to be taken for that. */
const said = computed(() => {
  const { patch, truncated, omitted_by_budget: omitted } = found.value ?? {}
  if (omitted || (truncated && !patch)) return t('board.overview.tooLarge')
  if (truncated) return t('board.overview.cut')
  return patch ? '' : t('board.overview.noPatch')
})
</script>

<style scoped>
.patch { display: grid; row-gap: 8px; }
.patch__said { margin: 0; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.patch__again { margin-inline-start: 10px; padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-ink-2); font: inherit; letter-spacing: inherit; text-decoration: underline; text-underline-offset: 3px; }
.patch__again:hover { color: var(--nk-hover-ink); }
</style>
