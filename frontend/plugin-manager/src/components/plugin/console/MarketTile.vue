<template>
  <ConsoleCard
    class="market-tile"
    :title="plugin.name"
    :desc="desc"
    :open-label="w('installed.openLabel', { name: plugin.name })"
    :busy="!!progress"
    :data-market-id="plugin.id"
    :data-action="action.kind"
    data-yui-guide-id="market-panel-card"
    @open="emit('open')"
  >
    <template #corner><PluginCardMotif :plugin-id="motifKey" /></template>
    <template #meta>
      <span>{{ plugin.author?.name || t('market.unknownAuthor') }}</span>
      <template v-if="typeof plugin.downloads === 'number'">
        <span class="market-tile__sep" aria-hidden="true">·</span>
        <span class="market-tile__num">{{ w('market.downloads', { count: formatCount(plugin.downloads) }, plugin.downloads) }}</span>
      </template>
      <span v-if="awaitingReply > 0" class="market-tile__chip" data-testid="market-awaiting-reply">{{ t('marketFeedback.awaitingReply') }} {{ awaitingReply }}</span>
      <span v-if="yanked" class="market-tile__chip market-tile__chip--danger" :title="t('market.yankedDefault')">{{ t('market.yanked') }}</span>
    </template>

    <!-- The install under way, on the card it is for: the stage, how far, details and cancel. -->
    <template v-if="progress" #below>
      <div class="market-tile__progress" role="status" :aria-label="w('market.progress.label', { name: plugin.name })" data-testid="market-tile-progress">
        <div class="market-tile__bar" aria-hidden="true"><span :style="{ width: `${progress.percent}%` }" /></div>
        <div class="market-tile__progress-line">
          <span class="market-tile__stage">{{ progress.stage }}</span>
          <span class="market-tile__num">{{ progress.percent }}%</span>
          <button type="button" class="market-tile__link" data-testid="market-tile-progress-details" @click="emit('progress')">{{ w('market.progress.view') }}</button>
          <button v-if="progress.cancellable" type="button" class="market-tile__link" data-testid="market-tile-progress-cancel" @click="emit('cancel')">{{ w('market.progress.cancel') }}</button>
        </div>
      </div>
    </template>

    <template #foot>
      <span v-if="plugin.tags?.length" class="market-tile__tags">
        <span v-for="tag in plugin.tags.slice(0, 2)" :key="tag" class="market-tile__tag">{{ tag }}</span>
      </span>
      <span class="market-tile__end">
        <el-button
          v-if="action.kind === 'install'"
          type="primary"
          plain
          size="small"
          :loading="installing"
          :disabled="installing || !!progress"
          data-testid="market-tile-action"
          @click="emit('install')"
        >{{ installing ? t('market.installing') : w('market.action.install') }}</el-button>
        <el-button
          v-else-if="action.kind === 'upgrade' || action.kind === 'override_builtin'"
          type="primary"
          plain
          size="small"
          :loading="upgrading"
          :disabled="upgrading || !!progress"
          data-testid="market-tile-action"
          @click="emit('upgrade')"
        >{{ upgrading ? t('market.upgrading') : w('market.action.upgrade', { version: `v${plugin.version}` }) }}</el-button>
        <span v-else class="market-tile__done" data-testid="market-tile-action">
          <NekoIcon v-if="action.kind === 'installed' || action.kind === 'builtin'" :icon="iconCheck" class="market-tile__check" />
          <span>{{ doneText }}</span>
        </span>
      </span>
    </template>
  </ConsoleCard>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ConsoleCard from '@/components/console/ConsoleCard.vue'
import { iconCheck } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import PluginCardMotif from '@/components/plugin/PluginCardMotif.vue'
import type { MarketWorkbenchItem } from '@/composables/useMarketWorkbench'
import type { MarketPluginAction } from '@/utils/marketPluginInstallState'
import { usePluginConsoleWords } from './words'

export interface TileProgress {
  percent: number
  stage: string
  cancellable: boolean
}

const props = withDefaults(defineProps<{
  plugin: MarketWorkbenchItem
  action: MarketPluginAction
  installing?: boolean
  upgrading?: boolean
  yanked?: boolean
  awaitingReply?: number
  progress?: TileProgress | null
}>(), { installing: false, upgrading: false, yanked: false, awaitingReply: 0, progress: null })

const emit = defineEmits<{ open: []; install: []; upgrade: []; progress: []; cancel: [] }>()
const { t } = useI18n()
const { w } = usePluginConsoleWords()

// "Downloads" says what the number is; a plugin that says nothing about itself has no line.
const desc = computed(() => (props.plugin.short_description || props.plugin.description || '').trim())
// The corner art is picked by a stable key: the slug, which is also what installs it under.
const motifKey = computed(() => props.plugin.slug || String(props.plugin.rawId))

const doneText = computed(() => {
  switch (props.action.kind) {
    case 'builtin': return w('market.action.builtin')
    case 'blocked': return w('market.action.blocked')
    case 'unavailable': return w('market.action.unavailable')
    default: return w('market.action.installed')
  }
})

function formatCount(count: number): string {
  if (count >= 1000) return `${(count / 1000).toFixed(1)}k`
  return String(count || 0)
}
</script>

<style scoped>
.market-tile :deep(.plugin-card-motif) {
  --motif-rest-opacity: calc(.31 - var(--motif-day-mix) * .06);
  --motif-hover-opacity: calc(.45 - var(--motif-day-mix) * .09);
  top: -16px; right: -16px; width: clamp(92px, 34%, 114px);
  -webkit-mask-image: radial-gradient(120% 115% at 94% 6%, black 46%, transparent 92%);
  mask-image: radial-gradient(120% 115% at 94% 6%, black 46%, transparent 92%);
}
.market-tile:hover :deep(.plugin-card-motif) { opacity: var(--motif-hover-opacity); transform: scale(1.03); }
.market-tile__sep { color: var(--nk-ink-3); }
.market-tile__num { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; letter-spacing: calc(var(--nk-ls, 1) * .04em); }
.market-tile__chip {
  display: inline-flex; align-items: center; height: 20px; padding: 0 8px; border-radius: var(--nk-r-pill);
  background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap;
}
.market-tile__chip--danger { background: var(--nk-danger-soft); color: var(--nk-danger); }
.market-tile__tags { display: inline-flex; align-items: baseline; gap: 6px; min-width: 0; overflow: hidden; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.market-tile__tag { overflow: hidden; text-overflow: ellipsis; }
.market-tile__tag + .market-tile__tag::before { content: "·"; margin-inline-end: 6px; color: var(--nk-ink-3); }
/* As tall as the small button whether it holds one or a word ("installed"), so a card's foot does
   not change height with it and its tags stay in line with the other cards of the row. */
.market-tile__end { display: inline-flex; align-items: center; min-height: var(--el-component-size-small, 24px); margin-inline-start: auto; flex: none; }
.market-tile__done { display: inline-flex; align-items: center; gap: 4px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.market-tile__check { width: 14px; height: 14px; }

.market-tile__progress { display: flex; flex-direction: column; gap: 6px; }
.market-tile__bar { height: 4px; border-radius: var(--nk-r-pill); background: var(--nk-surface-sunken); overflow: hidden; }
.market-tile__bar > span { display: block; height: 100%; border-radius: inherit; background: var(--nk-primary); transition: width var(--nk-t-base) var(--nk-ease); }
.market-tile__progress-line { display: flex; align-items: baseline; gap: 8px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.market-tile__stage { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.market-tile__link {
  padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; font-weight: 500; letter-spacing: inherit;
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.market-tile__link:first-of-type { margin-inline-start: auto; }
.market-tile__link:hover { text-decoration-color: currentColor; }
@media (prefers-reduced-motion: reduce) { .market-tile__bar > span { transition: none; } }
</style>
