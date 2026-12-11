<template>
  <!-- NekoPower is on and was pressed: what switching it off comes to, and the button that does it. Where it
       stands is up to what it comes out of (`from`). -->
  <section
    ref="card" class="power-card" :class="`power-card--${from}`" role="dialog" :aria-labelledby="titleId" :aria-describedby="thenId"
    tabindex="-1" data-testid="power-card" @keydown.esc.stop="emit('close', true)"
  >
    <div class="power-card__top">
      <span class="power-card__cat"><FamiliarAvatar avatar="boss" look="idle" :leader="true" :size="84" /></span>
      <div class="power-card__said">
        <h2 :id="titleId" class="power-card__title">{{ w('ask') }}</h2>
        <p v-if="now" class="power-card__now" data-testid="power-card-now">{{ now }}</p>
      </div>
    </div>
    <p v-if="warning" class="power-card__warn" role="alert" data-testid="power-card-warning">{{ warning }}</p>
    <!-- Not disabled while it is at it: the keyboard would lose its place on it. -->
    <el-button class="power-card__go" :aria-busy="busy" data-testid="power-card-sleep" @click="busy || emit('sleep')">{{ w('sleep') }}</el-button>
    <p :id="thenId" class="power-card__then">{{ w('then') }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { getBoard } from '@/api/console'
import type { BoardCard } from '@/api/console'
import FamiliarAvatar from '@/components/power/colony/FamiliarAvatar.vue'
import { narrate } from '@/components/power/colony/canvas/narrate'
import { usePowerCardWords } from './powerCardWords'

defineProps<{
  /** Where what was pressed is from here: `left` of it, or `above` its right end. */
  from: 'left' | 'above'
  /** Why it did not take, once it was tried. */
  warning: string
  busy: boolean
}>()
const emit = defineEmits<{ sleep: []; close: [back: boolean] }>()
const { t } = useI18n()
const { w } = usePowerCardWords()
const titleId = useId()
const thenId = useId()
const card = ref<HTMLElement | null>(null)

// Who is at what, said as on the first page; nothing until it is read, or where there is nobody.
const everyone = ref<BoardCard[]>([])
const now = computed(() => {
  const all = everyone.value
  if (!all.length) return ''
  const at = (state: string) => all.filter((each) => each.state === state)
  return narrate({
    waiting: at('waiting_user').map((each) => each.name || t(`power.home.presets.${each.preset}`)),
    busy: at('working').length, idle: at('idle').length, sleeping: at('asleep').length, total: all.length,
  }, t)
})
onMounted(async () => {
  card.value?.focus({ preventScroll: true })
  try {
    const { projects = [], loose = [], channels = [] } = await getBoard()
    everyone.value = [...projects.flatMap((each) => each.members), ...loose, ...channels.flatMap((each) => each.card ?? [])]
  } catch {
    // Left unsaid.
  }
})
</script>

<style scoped>
.power-card { box-sizing: border-box; width: 336px; padding: 18px 20px; border-radius: var(--nk-r-card); border: 1px solid var(--nk-line); background: var(--nk-surface-solid); color: var(--nk-ink); box-shadow: var(--nk-shadow-2); text-align: start; white-space: normal; cursor: default; }
.power-card:focus { outline: none; }
/* Where it comes out of. */
.power-card::before { content: ""; position: absolute; width: 10px; height: 10px; border: 1px solid var(--nk-line); border-width: 0 0 1px 1px; background: var(--nk-surface-solid); transform: rotate(45deg); }
.power-card--left::before { left: -6px; top: 18px; }
.power-card--above::before { right: 22px; top: -6px; rotate: 90deg; }
.power-card__top { display: flex; align-items: center; gap: 16px; }
.power-card__cat { flex: none; position: relative; display: grid; place-items: center; width: 92px; height: 84px; }
.power-card__cat::before { content: ""; position: absolute; inset: 4px 2px; border-radius: 50%; background: var(--nk-primary-soft); }
.power-card__cat > :deep(*) { position: relative; }
.power-card__said { min-width: 0; }
.power-card__title { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-row-track); }
.power-card__now { margin: 6px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.power-card__warn { margin: 12px 0 0; padding: 8px 12px; border-radius: var(--nk-r-row); background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.power-card__go { display: flex; width: 100%; height: 40px; margin: 16px 0 0; }
.power-card__go[aria-busy="true"] { cursor: progress; opacity: .6; }
.power-card__then { margin: 10px 2px 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); text-align: center; text-wrap: balance; }
</style>
