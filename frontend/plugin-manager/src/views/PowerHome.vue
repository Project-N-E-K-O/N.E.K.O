<template>
  <div class="power-home">
    <!-- Into the entry's head, beside the line on where things stand; here where there is no head (a test mounting the page alone). -->
    <Teleport defer :to="head?.actions.value ?? 'body'" :disabled="!head?.actions.value">
      <!-- The agency is a window of its own; the one lit button here stays "summon". -->
      <el-button class="agency-door" data-testid="open-agency" @click="openAgency()"><span class="nk-capbox">{{ t('power.home.agency') }}</span></el-button>
      <el-button
        :type="asking ? 'default' : 'primary'" class="create nk-starcorner" data-testid="familiar-create" @click="openCreate"
      ><NekoIcon :icon="iconPlus" /><span class="nk-capbox">{{ t('power.home.create') }}</span></el-button>
    </Teleport>
    <FamiliarColony v-if="view === 'colony'" ref="board" @asking="asking = $event">
      <template #trail><ViewSwitch :view="view" @show="show" /></template>
    </FamiliarColony>
    <template v-else>
      <!-- The cards are loaded when they are first asked for. -->
      <FamiliarBoard ref="board" />
      <div class="trail"><ViewSwitch :view="view" @show="show" /></div>
    </template>
    <PowerBar />
    <!-- Loaded when first asked for: the form and what it is drawn with are not part of the first page. -->
    <NewFamiliarDialog v-if="asked" v-model="creating" @made="made" />
  </div>
</template>

<script setup lang="ts">
import { defineAsyncComponent, defineComponent, h, nextTick, ref } from 'vue'
import type { PropType } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { iconPlus } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FamiliarColony from '@/components/power/colony/FamiliarColony.vue'
import PowerBar from '@/components/power/home/PowerBar.vue'
import { useConsoleHead } from '@/components/layout/consoleNav'
import { onPowerFlipped } from '@/composables/usePowerState'
import { nkFlash } from '@/motion/nkFlash'
import { openAgency } from '@/utils/openAgency'

const FamiliarBoard = defineAsyncComponent(() => import('@/components/power/home/FamiliarBoard.vue'))
const NewFamiliarDialog = defineAsyncComponent(() => import('@/components/power/home/NewFamiliarDialog.vue'))
const VIEWS = ['colony', 'list'] as const
type View = (typeof VIEWS)[number]
const VIEW_KEY = 'neko-power-home-view'
const { t } = useI18n()
const router = useRouter()
const head = useConsoleHead()
// Whichever of the two is shown: both can be asked to read the board anew.
const board = ref<{ load: () => unknown } | null>(null)
// The switch is in the titlebar: once it was flipped, the board is read anew.
onPowerFlipped(() => { void board.value?.load() })
// The colony unless the user chose the list; kept in this browser.
const view = ref<View>(kept())
// One lit button on the screen: while a question waits on the canvas, its "allow" is; "summon" otherwise.
const asking = ref(false)

/** The two ways the familiars are shown, at the end of the line below them. */
const ViewSwitch = defineComponent({
  props: { view: { type: String as PropType<View>, required: true } },
  emits: ['show'],
  setup(props, { emit }) {
    return () => h('div', { class: 'views', role: 'group', 'aria-label': t('power.home.view') }, VIEWS.map(name => h('button', {
      type: 'button', class: ['view', { on: props.view === name }], 'aria-pressed': props.view === name, 'data-view': name,
      onClick: (event: MouseEvent) => emit('show', name, event),
    }, t(`power.home.views.${name}`))))
  },
})

function kept(): View {
  try {
    return localStorage.getItem(VIEW_KEY) === 'list' ? 'list' : 'colony'
  } catch {
    return 'colony'
  }
}
function show(name: View, event?: MouseEvent) {
  const changed = view.value !== name
  // The switch is drawn anew with the view it belongs to: the focus goes with it to the same choice.
  const focused = changed && event?.currentTarget instanceof HTMLElement && document.activeElement === event.currentTarget
  view.value = name
  if (name !== 'colony') asking.value = false
  if (focused) void nextTick(() => document.querySelector<HTMLElement>(`.power-home [data-view="${name}"]`)?.focus())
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
.trail { display: flex; justify-content: flex-end; }
.power-home :deep(.views) { flex: none; display: flex; gap: 2px; padding: 2px; background: var(--nk-surface-sunken); border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-pill); }
.power-home :deep(.view) { font: 500 var(--nk-fs-sm) / 1 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .08em); color: var(--nk-ink-2); background: none; border: 0; border-radius: var(--nk-r-pill); padding: 6px 14px; cursor: pointer; transition: background var(--nk-t-base), color var(--nk-t-base); }
.power-home :deep(.view:hover:not(.on)) { color: var(--nk-ink); background: var(--nk-primary-soft); }
.power-home :deep(.view.on) { color: var(--nk-on-lit); background: var(--nk-lit); box-shadow: var(--nk-lit-glow); }
.power-home :deep(.view:focus-visible) { outline: 2px solid var(--nk-primary); outline-offset: 2px; }
.create, .agency-door { height: auto; padding: 9px 18px; }
/* As tall as the one beside it, whose icon makes it so. */
.agency-door { min-height: 36px; }
/* While the page is switched away and back (both there a moment, the old one fading): only the newer button shows. */
.create:has(~ .create), .agency-door:has(~ .agency-door) { display: none; }
@media (prefers-reduced-motion: reduce) { .power-home :deep(.view) { transition: none; } }
</style>
