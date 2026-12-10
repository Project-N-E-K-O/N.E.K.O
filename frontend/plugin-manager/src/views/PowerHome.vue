<template>
  <div class="power-home">
    <PowerBar />
    <div class="actions">
      <div class="views" role="group" :aria-label="t('power.home.view')">
        <button
          v-for="name in VIEWS" :key="name" type="button" class="view" :class="{ on: view === name }"
          :aria-pressed="view === name" :data-view="name" @click="show(name, $event)"
        >{{ t(`power.home.views.${name}`) }}</button>
      </div>
      <button type="button" class="el-button el-button--primary create nk-starcorner" data-testid="familiar-create" @click="openCreate">＋ {{ t('power.home.create') }}</button>
    </div>
    <FamiliarColony v-if="view === 'colony'" ref="board" />
    <!-- The cards are loaded when they are first asked for. -->
    <FamiliarBoard v-else ref="board" />
    <!-- Loaded when first asked for: the form and what it is drawn with are not part of the first page. -->
    <NewFamiliarDialog v-if="asked" v-model="creating" @made="made" />
  </div>
</template>

<script setup lang="ts">
import { defineAsyncComponent, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import FamiliarColony from '@/components/power/colony/FamiliarColony.vue'
import PowerBar from '@/components/power/home/PowerBar.vue'
import { onPowerFlipped } from '@/composables/usePowerState'
import { nkFlash } from '@/motion/nkFlash'

const FamiliarBoard = defineAsyncComponent(() => import('@/components/power/home/FamiliarBoard.vue'))
const NewFamiliarDialog = defineAsyncComponent(() => import('@/components/power/home/NewFamiliarDialog.vue'))
const VIEWS = ['colony', 'list'] as const
type View = (typeof VIEWS)[number]
const VIEW_KEY = 'neko-power-home-view'
const { t } = useI18n()
const router = useRouter()
// Whichever of the two is shown: both can be asked to read the board anew.
const board = ref<{ load: () => unknown } | null>(null)
// The switch is in the titlebar: once it was flipped, the board is read anew.
onPowerFlipped(() => { void board.value?.load() })
// The colony unless the user chose the list; kept in this browser.
const view = ref<View>(kept())

function kept(): View {
  try {
    return localStorage.getItem(VIEW_KEY) === 'list' ? 'list' : 'colony'
  } catch {
    return 'colony'
  }
}
function show(name: View, event?: MouseEvent) {
  const changed = view.value !== name
  view.value = name
  if (changed && event?.currentTarget instanceof Element) nkFlash(event.currentTarget)
  try {
    localStorage.setItem(VIEW_KEY, name)
  } catch {
    // Storage that is switched off: the choice holds until the page is left.
  }
}
const asked = ref(false)
const creating = ref(false)

function openCreate() {
  asked.value = true
  creating.value = true
}

/** A familiar was made: its own page in the familiar space is where the user goes on from. */
function made(project: string, sessionId: string) {
  void board.value?.load()
  void router.push({ path: '/familiars/space', query: { project, familiar: sessionId } })
}
</script>

<style scoped>
.power-home { max-width: 1400px; margin: 0 auto; padding: var(--nk-s-6); display: flex; flex-direction: column; gap: var(--nk-s-4); }
.actions { display: flex; align-items: center; justify-content: space-between; gap: var(--nk-s-3); flex-wrap: wrap; }
.views { display: flex; gap: 2px; padding: 2px; background: var(--nk-surface-sunken); border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-pill); }
.view { font: 500 var(--nk-fs-sm) / 1 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .08em); color: var(--nk-ink-2); background: none; border: 0; border-radius: var(--nk-r-pill); padding: 6px 14px; cursor: pointer; transition: background var(--nk-t-base), color var(--nk-t-base); }
.view:hover:not(.on) { color: var(--nk-ink); background: var(--nk-primary-soft); }
.view.on { color: var(--nk-on-lit); background: var(--nk-lit); box-shadow: var(--nk-lit-glow); }
.view:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: 2px; }
.create { height: auto; padding: 9px 18px; }
@media (prefers-reduced-motion: reduce) { .view { transition: none; } }
</style>
