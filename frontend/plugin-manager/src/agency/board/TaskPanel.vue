<template>
  <div class="tpanel">
    <section><h3>{{ t('board.overview.asked') }}</h3><p class="tpanel__told">{{ task.told }}</p><p class="tpanel__note">{{ spent }}</p></section>
    <section v-if="task.steps.length">
      <h3>{{ t('board.overview.plan') }}</h3>
      <StepList class="tpanel__steps" :steps="task.steps" />
    </section>
    <section v-if="plan"><h3 v-if="!task.steps.length">{{ t('board.overview.plan') }}</h3><ProseText :text="plan" /></section>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getCommissionPlan } from '@/api/console'
import StepList from './StepList.vue'
import type { TaskView } from './task'
import ProseText from '../components/ProseText'
import { spanWords } from '../format'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** All of what it was told, every step of its list, and the plan the user agreed to where there was one. */
const props = defineProps<{ commission: string; task: TaskView }>()
const words = useWords()
const { t, n } = words
const now = useNow()
const plan = ref('')
onMounted(async () => {
  try {
    const found = await getCommissionPlan(props.commission)
    if (found.available) plan.value = found.content
  } catch {
    // Its list says as much.
  }
})
const spent = computed(() => [props.task.acts ? n('board.overview.steps', props.task.acts) : '', props.task.from ? spanWords((props.task.to ?? now.value) - props.task.from, words) : ''].filter(Boolean).join(' · '))
</script>

<style scoped>
.tpanel { display: grid; row-gap: 28px; }
h3 { margin: 0 0 12px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.tpanel__told { margin: 0; color: var(--nk-ink); font: var(--nk-type-hint); font-size: var(--nk-fs-md); line-height: 1.75; letter-spacing: var(--nk-type-hint-track); white-space: pre-wrap; overflow-wrap: anywhere; }
.tpanel__note { margin: 10px 0 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.tpanel__steps { row-gap: 14px; }
.tpanel__steps :deep(.steps__one) { align-items: start; }
.tpanel__steps :deep(.steps__text) { white-space: normal; overflow-wrap: anywhere; }
</style>
