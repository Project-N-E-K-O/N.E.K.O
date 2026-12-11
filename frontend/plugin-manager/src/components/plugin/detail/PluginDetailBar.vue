<template>
  <!-- The one bar over a plugin's page: back, the plugin and how it stands, which side is looked at
       (its panel, or its details), and what can be done. It stays put whatever is below it. -->
  <header ref="bar" class="plugin-bar" data-yui-guide-id="plugin-detail-header" :data-narrow="narrow">
    <BackLink class="plugin-bar__back" to="/plugins" :label="t('nav.pluginsSection')" data-yui-guide-id="plugin-detail-back" />
    <template v-if="name">
      <h1 class="plugin-bar__name" :title="name" data-yui-guide-id="plugin-detail-title">{{ name }}</h1>
      <!-- The plugin's own switch, with its name before it and how it stands after it: all one thing. -->
      <span class="plugin-bar__state" :class="{ 'has-switch': !folds.use }">
        <el-switch
          v-if="!folds.use"
          size="small"
          :model-value="used"
          :loading="switching"
          :disabled="switching || starting"
          :aria-label="w('installed.switchLabel', { name })"
          data-testid="plugin-detail-switch"
          @update:model-value="emit('flip', !!$event)"
        />
        <StateDot :kind="state.kind" :text="state.text" :title="state.text" data-testid="detail-state" />
        <router-link v-if="diagnoseTo" class="plugin-bar__link" :to="diagnoseTo" data-testid="detail-diagnose">{{ w('installed.diagnose') }}</router-link>
      </span>
      <SegmentSwitch
        v-if="sides.length"
        ref="segment"
        :model-value="side"
        :items="sides"
        :label="d('side.label')"
        :id-prefix="idPrefix"
        data-testid="plugin-detail-sides"
        @update:model-value="emit('update:side', $event as PluginSide)"
      />
      <div class="plugin-bar__end" data-yui-guide-id="plugin-detail-actions">
        <!-- Only the panel is enlarged. On the details it is not seen but keeps its place: nothing on the bar moves. -->
        <button v-if="sides.length && !folds.enlarge" type="button" class="plugin-bar__link plugin-bar__enlarge" :class="{ 'is-off': side !== 'panel' }" :title="t('plugins.ui.focusHint')" data-testid="focus-enter" @click="emit('enlarge')">
          <ConsoleIcon name="expand" class="plugin-bar__icon" />
          <span>{{ d('panel.enlarge') }}</span>
        </button>
        <slot name="menu" :folds="folds" />
      </div>
    </template>
  </header>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useResizeObserver } from '@vueuse/core'
import BackLink from '@/components/console/BackLink.vue'
import ConsoleIcon from '@/components/console/ConsoleIcon.vue'
import SegmentSwitch, { type SegmentItem } from '@/components/console/SegmentSwitch.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import type { PluginSide } from './pluginPlace'
import { usePluginDetailWords } from './words'

defineProps<{
  /** Empty while the plugin is being read, or when there is none: the bar is there all the same. */
  name: string
  state: { kind: StateKind; text: string }
  /** Where to look into it, for a plugin stopped by an error. */
  diagnoseTo?: RouteLocationRaw | null
  /** The sides there are to choose from; none for a plugin without a panel. */
  sides: readonly SegmentItem[]
  side: PluginSide | null
  idPrefix: string
  used: boolean
  switching: boolean
  starting: boolean
}>()
const emit = defineEmits<{ 'update:side': [side: PluginSide]; flip: [on: boolean]; enlarge: [] }>()

const { t } = useI18n()
const { w } = usePluginConsoleWords()
const { d } = usePluginDetailWords()

// What does not fit gives way in turn: the state's word, enlarging (to "more"), the word to go back,
// at last the switch (to "more"). The name is cut short; the sides always stay, and their names are
// longer in some languages: what they take beyond the usual is not there for the rest.
const bar = ref<HTMLElement | null>(null)
const segment = ref<InstanceType<typeof SegmentSwitch> | null>(null)
const width = ref(Number.POSITIVE_INFINITY)
const SIDES_USUAL = 126
function measure() {
  const whole = bar.value?.offsetWidth
  if (!whole) return
  const sides = (segment.value?.$el as HTMLElement | undefined)?.offsetWidth ?? 0
  width.value = whole - Math.max(0, sides - SIDES_USUAL)
}
onMounted(measure)
useResizeObserver([bar, computed(() => segment.value?.$el as HTMLElement | undefined)], measure)
const narrow = computed(() => (width.value < 400 ? 4 : width.value < 560 ? 3 : width.value < 680 ? 2 : width.value < 800 ? 1 : 0))
/** What is in "more" instead of on the bar. */
const folds = computed(() => ({ enlarge: narrow.value >= 2, use: narrow.value >= 4 }))
</script>

<style scoped>
.plugin-bar {
  position: relative; z-index: 4; flex: none; display: flex; align-items: center; gap: var(--nk-s-4); height: var(--plugin-bar-h, 56px); box-sizing: border-box;
  padding-inline: var(--console-gutter); border-bottom: 1px solid var(--nk-line); min-width: 0;
}
.plugin-bar__back { flex: none; }
.plugin-bar__name {
  flex: 0 1 auto; min-width: 0; margin: 0; color: var(--nk-ink); font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.plugin-bar__state { flex: none; display: inline-flex; align-items: center; gap: 10px; }
.plugin-bar:is([data-narrow='0'], [data-narrow='1']) .plugin-bar__state { margin-inline-end: var(--nk-s-2); }
/* The switch says on and off; the dot is there for what it cannot say (starting, stopped by an error). */
.plugin-bar__state.has-switch :deep(:is(.state-dot--on, .state-dot--off) .state-dot__dot) { display: none; }
.plugin-bar__end { flex: none; display: flex; align-items: center; gap: var(--nk-s-4); margin-inline-start: auto; }
.plugin-bar__link {
  display: inline-flex; align-items: center; gap: 6px; margin: 0; padding: 0; border: 0; background: none; cursor: pointer; white-space: nowrap;
  color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track);
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.plugin-bar__link:hover { text-decoration-color: currentColor; }
.plugin-bar__link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; border-radius: 4px; }
.plugin-bar__enlarge { text-decoration: none; height: 32px; transition: opacity var(--nk-t-base) var(--nk-ease), visibility var(--nk-t-base) var(--nk-ease); }
.plugin-bar__enlarge.is-off { opacity: 0; visibility: hidden; }
@media (prefers-reduced-motion: reduce) { .plugin-bar__enlarge { transition: none; } }
.plugin-bar__icon { font-size: 16px; }

.plugin-bar:is([data-narrow='1'], [data-narrow='2'], [data-narrow='3'], [data-narrow='4']) .plugin-bar__state :deep(.state-dot__text) {
  position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;
}
.plugin-bar:is([data-narrow='2'], [data-narrow='3'], [data-narrow='4']) { gap: var(--nk-s-3); }
.plugin-bar[data-narrow='4'] { gap: var(--nk-s-2); padding-inline: var(--nk-s-3); }
.plugin-bar:is([data-narrow='3'], [data-narrow='4']) .plugin-bar__back { padding-inline-end: 6px; }
.plugin-bar:is([data-narrow='3'], [data-narrow='4']) .plugin-bar__back :deep(span) {
  position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;
}
</style>
