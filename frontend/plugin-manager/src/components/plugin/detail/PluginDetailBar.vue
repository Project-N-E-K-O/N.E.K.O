<template>
  <!-- The one bar over a plugin's page: back, the plugin and how it stands (which opens the card with its own
       switch), in the middle which side is looked at (its panel, or its details), and at the end what can be
       done. It stays put whatever is below it. -->
  <header ref="bar" class="plugin-bar" data-yui-guide-id="plugin-detail-header" :class="{ 'is-centered': centered }" :data-narrow="narrow">
    <div class="plugin-bar__lead">
      <BackLink ref="back" class="plugin-bar__back" to="/plugins" :label="t('nav.pluginsSection')" data-yui-guide-id="plugin-detail-back" />
      <template v-if="name">
        <h1 ref="title" class="plugin-bar__name" :title="name" data-yui-guide-id="plugin-detail-title">{{ name }}</h1>
        <div ref="holder" class="plugin-bar__use" @keydown.esc="close(true)">
          <button
            ref="chip"
            type="button"
            class="plugin-bar__state"
            aria-haspopup="dialog"
            :aria-expanded="open"
            :aria-label="`${name} · ${stands.text}`"
            :title="stands.text"
            data-testid="plugin-detail-state"
            @click="open = !open"
          >
            <StateDot :kind="stands.kind" :text="stands.text" data-testid="detail-state" />
            <span class="plugin-bar__caret" aria-hidden="true" />
          </button>
          <MotionTransition preset="quiet" mode="out-in">
            <PluginUseCard
              v-if="open"
              class="plugin-bar__card"
              :style="{ left: `${cardShift}px`, maxWidth: `${cardRoom}px`, '--tip': `${cardTip}px` }"
              :name="name"
              :state="stands"
              :running="state.kind === 'on'"
              :diagnose-to="diagnoseTo"
              :used="used"
              :busy="busy || starting"
              :once="once"
              @flip="emit('flip', $event)"
              @close="close"
            />
          </MotionTransition>
        </div>
      </template>
    </div>
    <template v-if="name">
      <SectionTabs
        v-if="sides.length"
        ref="tabs"
        class="plugin-bar__sides"
        :model-value="side"
        :items="sides"
        :label="d('side.label')"
        :id-prefix="idPrefix"
        panel-each
        data-testid="plugin-detail-sides"
        @update:model-value="emit('update:side', $event as PluginSide)"
      />
      <div ref="end" class="plugin-bar__end">
        <!-- Only the panel is enlarged. On the details it is not seen but keeps its place: nothing on the bar moves. -->
        <button v-if="sides.length && !folds.enlarge" type="button" class="plugin-bar__enlarge" :class="{ 'is-off': side !== 'panel' }" :title="t('plugins.ui.focusHint')" data-testid="focus-enter" @click="emit('enlarge')">
          <NekoIcon :icon="iconExpand" class="plugin-bar__icon" />
          <span>{{ d('panel.enlarge') }}</span>
        </button>
        <slot name="menu" :folds="folds" />
      </div>
    </template>
  </header>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { ComponentPublicInstance } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useResizeObserver } from '@vueuse/core'
import BackLink from '@/components/console/BackLink.vue'
import { iconExpand } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import SectionTabs, { type SectionTab } from '@/components/console/SectionTabs.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import { usePopCard } from '@/composables/usePopCard'
import MotionTransition from '@/motion/MotionTransition.vue'
import type { PluginSide } from './pluginPlace'
import PluginUseCard from './PluginUseCard.vue'
import { usePluginDetailWords } from './words'

const props = defineProps<{
  /** Empty while the plugin is being read, or when there is none: the bar is there all the same. */
  name: string
  state: { kind: StateKind; text: string }
  /** Where to look into it, for a plugin stopped by an error. */
  diagnoseTo?: RouteLocationRaw | null
  /** The sides there are to choose from; none for a plugin without a panel. */
  sides: readonly SectionTab[]
  side: PluginSide | null
  idPrefix: string
  used: boolean
  /** Its switch is under way. */
  busy: boolean
  starting: boolean
  /** It only starts and stops (PluginUseCard). */
  once?: boolean
}>()
const emit = defineEmits<{ 'update:side': [side: PluginSide]; flip: [on: boolean]; enlarge: [] }>()

const { t } = useI18n()
const { d } = usePluginDetailWords()
const { holder, open, close } = usePopCard()
/** How it stands; while its switch is under way, that. */
const stands = computed<{ kind: StateKind; text: string }>(() => (props.busy ? { kind: 'wait', text: d('use.busy') } : props.state))

// The sides are in the middle of the bar while what is before and after them leaves them that place; else they
// follow what is before them. What does not fit then gives way in turn: enlarging (to "more"), the word to go
// back, the state's word. The name is cut short; the sides always stay.
const bar = ref<HTMLElement | null>(null)
const back = ref<ComponentPublicInstance | null>(null)
const title = ref<HTMLElement | null>(null)
const chip = ref<HTMLElement | null>(null)
const tabs = ref<ComponentPublicInstance | null>(null)
const end = ref<HTMLElement | null>(null)
const elementOf = (instance: ComponentPublicInstance | null) => (instance?.$el ?? null) as HTMLElement | null

const width = ref(Number.POSITIVE_INFINITY)
const centered = ref(false)
/** How wide the two sides are in most languages: what they take beyond that (or leave) is the rest's. */
const SIDES_USUAL = 140
/** Between the sides and what is next to them, at least. */
const APART = 32
/** The card hangs from the state, over its start; moved back as far as it would leave the page. */
const CARD = 336
const cardShift = ref(0)
const cardRoom = ref(CARD)
const cardTip = ref(0)
function measure() {
  const whole = bar.value?.offsetWidth
  if (!whole) return
  const sides = elementOf(tabs.value)?.offsetWidth ?? 0
  width.value = whole + SIDES_USUAL - sides
  if (chip.value) {
    const start = chip.value.getBoundingClientRect().left - bar.value!.getBoundingClientRect().left
    cardRoom.value = Math.min(CARD, whole - 24)
    cardShift.value = Math.min(0, whole - 12 - cardRoom.value - start)
    cardTip.value = Math.min(26, chip.value.offsetWidth / 2 - 5) - cardShift.value
  }
  if (!sides || !title.value || !chip.value || !end.value) { centered.value = false; return }
  const { paddingLeft } = getComputedStyle(bar.value!)
  // The name as long as it is, not as it may be cut.
  const before = (elementOf(back.value)?.offsetWidth ?? 0) + title.value.scrollWidth + chip.value.offsetWidth + 2 * 16
  centered.value = (whole - sides) / 2 - parseFloat(paddingLeft || '0') >= Math.max(before, end.value.offsetWidth) + APART
}
onMounted(measure)
useResizeObserver([bar, title, chip, end, computed(() => elementOf(tabs.value))], measure)
watch(() => [props.name, props.sides.length, open.value], measure, { flush: 'post' })
const narrow = computed(() => (width.value < 470 ? 3 : width.value < 600 ? 2 : width.value < 720 ? 1 : 0))
/** What is in "more" instead of on the bar. */
const folds = computed(() => ({ enlarge: narrow.value >= 1 }))
</script>

<style scoped>
.plugin-bar {
  position: relative; z-index: 4; flex: none; display: flex; align-items: center; gap: 0 var(--nk-s-5); height: var(--plugin-bar-h, 56px); box-sizing: border-box;
  padding-inline: var(--console-gutter); border-bottom: 1px solid var(--nk-line); min-width: 0;
}
/* As wide on either side of them: the sides are in the middle of it all. */
.plugin-bar.is-centered { display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); }
.plugin-bar__lead { flex: 0 1 auto; min-width: 0; display: flex; align-items: center; gap: var(--nk-s-4); }
.plugin-bar__back { flex: none; }
.plugin-bar__name {
  flex: 0 1 auto; min-width: 0; margin: 0; color: var(--nk-ink); font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.plugin-bar__use { flex: none; position: relative; margin-inline-start: -4px; }
.plugin-bar__state {
  display: inline-flex; align-items: center; gap: 8px; height: 30px; padding: 0 10px; border: 0; border-radius: var(--nk-r-pill); background: none; cursor: pointer;
  color: var(--nk-ink-2); transition: background-color var(--nk-t-base);
}
.plugin-bar__state:is(:hover, [aria-expanded='true']) { background: var(--nk-primary-soft); }
.plugin-bar__state:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 1px; }
.plugin-bar__caret { flex: none; width: 5px; height: 5px; border: solid currentColor; border-width: 0 1.5px 1.5px 0; transform: translateY(-2px) rotate(45deg); opacity: .7; transition: transform var(--nk-t-base) var(--nk-ease); }
.plugin-bar__state[aria-expanded='true'] .plugin-bar__caret { transform: translateY(1px) rotate(225deg); }
.plugin-bar__card { position: absolute; top: calc(100% + 19px); }
/* The two sides: an entry's tabs, their line on the bar's own. */
.plugin-bar__sides { flex: none; align-self: stretch; margin-bottom: -1px; box-shadow: none; }
.plugin-bar__sides :deep(.section-tabs__tab) { height: 100%; padding: 0 14px; font-size: var(--nk-fs-md); letter-spacing: calc(var(--nk-ls, 1) * .16em); }
.plugin-bar__end { flex: none; display: flex; align-items: center; justify-content: flex-end; gap: var(--nk-s-4); margin-inline-start: auto; }
.plugin-bar.is-centered .plugin-bar__end { justify-self: end; margin-inline-start: 0; }
.plugin-bar__enlarge {
  display: inline-flex; align-items: center; gap: 6px; height: 32px; margin: 0; padding: 0; border: 0; background: none; cursor: pointer; white-space: nowrap;
  color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track);
  transition: opacity var(--nk-t-base) var(--nk-ease), visibility var(--nk-t-base) var(--nk-ease);
}
.plugin-bar__enlarge:hover { text-decoration: underline; text-underline-offset: 4px; }
.plugin-bar__enlarge:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; border-radius: 4px; }
.plugin-bar__enlarge.is-off { opacity: 0; visibility: hidden; }
.plugin-bar__icon { width: 16px; height: 16px; }
@media (prefers-reduced-motion: reduce) { .plugin-bar__state, .plugin-bar__caret, .plugin-bar__enlarge { transition: none; } }

.plugin-bar:is([data-narrow='2'], [data-narrow='3']) { gap: 0 var(--nk-s-3); }
.plugin-bar:is([data-narrow='2'], [data-narrow='3']) .plugin-bar__lead { gap: var(--nk-s-3); }
.plugin-bar:is([data-narrow='2'], [data-narrow='3']) .plugin-bar__use { margin-inline-start: 0; }
.plugin-bar:is([data-narrow='2'], [data-narrow='3']) .plugin-bar__back { padding-inline-end: 6px; }
.plugin-bar:is([data-narrow='2'], [data-narrow='3']) .plugin-bar__back :deep(span),
.plugin-bar[data-narrow='3'] .plugin-bar__state :deep(.state-dot__text) {
  position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;
}
.plugin-bar[data-narrow='3'] { gap: 0 var(--nk-s-2); padding-inline: var(--nk-s-3); }
/* The start of the name is the last to go; from there on the sides are what is scrolled. */
.plugin-bar[data-narrow='3'] .plugin-bar__lead { flex-shrink: 1000; min-width: 96px; gap: var(--nk-s-2); }
.plugin-bar[data-narrow='3'] .plugin-bar__state { gap: 6px; padding: 0 6px; }
.plugin-bar[data-narrow='3'] .plugin-bar__sides { flex-shrink: 1; gap: 0; }
.plugin-bar[data-narrow='3'] .plugin-bar__sides :deep(.section-tabs__tab) { padding: 0 8px; font-size: var(--nk-fs-sm); }
</style>
