<template>
  <section class="usage" data-testid="usage-pane">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon data-testid="usage-error" />
    <template v-if="usage">
      <template v-if="usage.commission">
        <h4>{{ t('power.usage.inHand') }}</h4>
        <p class="text">{{ usage.commission.title }}</p>
        <div v-if="usage.commission.limit" class="bar" role="img" :aria-label="limitLine">
          <i :style="{ width: `${share}%` }" :class="{ near: share >= 80 }" />
        </div>
        <p class="muted" data-testid="usage-limit-line">{{ limitLine }}</p>
      </template>
      <h4>{{ t('power.usage.overall') }}</h4>
      <dl class="tiles" data-testid="usage-tiles">
        <div><dt>{{ t('power.usage.requests') }}</dt><dd>{{ usage.session.requests.toLocaleString() }}</dd></div>
        <div><dt>{{ t('power.usage.input') }}</dt><dd>{{ formatTokens(usage.session.input + usage.session.cache_read + usage.session.cache_write) }}</dd></div>
        <div><dt>{{ t('power.usage.cacheRead') }}</dt><dd>{{ formatTokens(usage.session.cache_read) }}</dd></div>
        <div><dt>{{ t('power.usage.output') }}</dt><dd>{{ formatTokens(usage.session.output) }}</dd></div>
        <div><dt>{{ t('power.usage.total') }}</dt><dd>{{ formatTokens(usage.session.tokens) }}</dd></div>
        <div v-if="context"><dt>{{ t('power.usage.context') }}</dt><dd>{{ context }}</dd></div>
      </dl>
      <div v-if="breakdown" class="breakdown" data-testid="usage-context-breakdown">
        <h4>
          {{ t('power.usage.breakdownTitle') }}
          <span v-if="breakdown.estimated" class="muted"> · {{ t('power.usage.estimated') }}</span>
        </h4>
        <div class="seg-bar" role="img" :aria-label="t('power.usage.breakdownTitle')">
          <span
            v-for="part in parts"
            :key="part.key"
            class="seg"
            :class="`seg--${part.key}`"
            :style="{ width: `${part.pct}%` }"
            :title="`${t(`power.usage.parts.${part.key}`)}: ${formatTokens(part.tokens)}`"
          />
        </div>
        <dl class="seg-legend">
          <div v-for="part in parts" :key="part.key" :data-part="part.key">
            <dt><i class="dot" :class="`seg--${part.key}`" />{{ t(`power.usage.parts.${part.key}`) }}</dt>
            <dd>{{ formatTokens(part.tokens) }}</dd>
          </div>
        </dl>
        <p class="muted">
          {{ t('power.usage.windowSummary', { compact: formatTokens(breakdown.compaction_window), hard: formatTokens(breakdown.hard_limit) }) }}
        </p>
      </div>
      <p class="muted">{{ t('power.usage.hint') }}</p>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getSessionContext, getSessionUsage } from '@/api/console'
import type { SessionContextBreakdown, SessionUsage } from '@/api/console'
import { describeConsoleError, formatTokens } from '../powerFormat'

/** What one familiar used over all it did, and how far the thing it has in hand is from where it stops to ask. */
const props = defineProps<{ sessionId: string; refresh?: unknown }>()
const { t, te } = useI18n()
const usage = ref<SessionUsage | null>(null)
const breakdown = ref<SessionContextBreakdown | null>(null)
const error = ref('')
let turn = 0

const share = computed(() => {
  const now = usage.value?.commission
  return now?.limit ? Math.min(100, Math.round((now.used / now.limit) * 100)) : 0
})
const limitLine = computed(() => {
  const now = usage.value?.commission
  if (!now) return ''
  return now.limit
    ? t('power.usage.ofLimit', { used: formatTokens(now.used), limit: formatTokens(now.limit) })
    : t('power.usage.noLimit', { used: formatTokens(now.used) })
})
const context = computed(() => {
  const now = usage.value
  if (!now?.session.context_tokens) return ''
  const window = now.window?.window
  return window
    ? `${Math.min(100, Math.round((now.session.context_tokens / window) * 100))}% (${formatTokens(now.session.context_tokens)})`
    : formatTokens(now.session.context_tokens)
})
const parts = computed(() => {
  const ctx = breakdown.value
  if (!ctx || !ctx.hard_limit) return []
  const total = Math.max(1, ctx.hard_limit)
  const used = Math.max(0, ctx.system + ctx.tools + ctx.space_brief + ctx.messages)
  const clampedBuffer = Math.min(Math.max(0, ctx.compact_buffer), Math.max(0, total - used))
  const raw = [
    { key: 'system', tokens: ctx.system },
    { key: 'tools', tokens: ctx.tools },
    { key: 'space_brief', tokens: ctx.space_brief },
    { key: 'messages', tokens: ctx.messages },
    { key: 'compact_buffer', tokens: clampedBuffer },
    { key: 'free', tokens: ctx.free },
  ] as const
  return raw.map(item => ({ ...item, pct: Math.max(0, Math.min(100, (item.tokens / total) * 100)) }))
})

async function loadContextSafe(sessionId: string) {
  try {
    if (typeof getSessionContext !== 'function') return null
    return await getSessionContext(sessionId)
  } catch {
    return null
  }
}

async function load() {
  const mine = ++turn
  // Load context breakdown independently so slow context diagnostics never block usage numbers.
  void loadContextSafe(props.sessionId).then((ctxRes) => {
    if (mine === turn) breakdown.value = ctxRes?.context ?? null
  })
  try {
    const answer = await getSessionUsage(props.sessionId)
    if (mine !== turn) return
    usage.value = answer
    error.value = ''
  } catch (failure) {
    if (mine !== turn) return
    error.value = describeConsoleError(failure, t, te)
  }
}
// Read again when what the familiar has in hand moved on (`refresh` changes then): the numbers
// stay meanwhile. Another familiar: none of the one before stay, read or not.
watch(() => [props.sessionId, props.refresh], ([sessionId], before) => {
  if (before && sessionId !== before[0]) {
    usage.value = null
    breakdown.value = null
    error.value = ''
  }
  void load()
}, { immediate: true })
</script>

<style scoped>
.usage h4 {
  margin: var(--nk-s-4) 0 var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: calc(var(--nk-ls, 1) * .12em);
  font-weight: 500;
  color: var(--nk-ink-3);
}

.usage h4:first-child {
  margin-top: 0;
}

.text {
  margin: 0 0 var(--nk-s-2);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.muted {
  margin: var(--nk-s-2) 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.6;
}

.bar {
  height: 6px;
  border-radius: var(--nk-r-pill);
  overflow: hidden;
  background: var(--nk-groove);
}

.bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--nk-lit);
  transition: width var(--nk-t-base) var(--nk-ease);
}

.bar i.near {
  background: var(--nk-warn);
}

/* ── Unified hairline-divided KPI strip ── */
.tiles {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  margin: 0;
  padding: var(--nk-s-2) 0;
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
}

.tiles > div {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--nk-s-2) var(--nk-s-3);
}

.tiles > div + div::before {
  content: "";
  position: absolute;
  inset: var(--nk-s-2) auto var(--nk-s-2) 0;
  width: 1px;
  background: var(--nk-line);
}

.tiles dt {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.tiles dd {
  margin: 0;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xl);
  font-weight: 500;
  line-height: 1.15;
  color: var(--nk-ink);
}

.breakdown {
  margin-top: var(--nk-s-4);
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.seg-bar {
  display: flex;
  height: 8px;
  border-radius: var(--nk-r-pill);
  overflow: hidden;
  background: var(--nk-groove);
}

.seg {
  display: block;
  height: 100%;
  min-width: 0;
}

.seg--system {
  background: var(--nk-primary);
}

.seg--tools {
  background: var(--nk-ok);
}

.seg--space_brief {
  background: color-mix(in srgb, var(--nk-primary) 55%, var(--nk-pink));
}

.seg--messages {
  background: var(--nk-warn);
}

.seg--compact_buffer {
  background: var(--nk-danger);
}

.seg--free {
  background: var(--nk-groove);
}

.seg-legend {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: var(--nk-s-2) var(--nk-s-4);
  margin: var(--nk-s-3) 0 var(--nk-s-2);
  font-size: var(--nk-fs-xs);
}

.seg-legend div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
  padding-bottom: var(--nk-s-1);
  border-bottom: 1px dashed var(--nk-line);
}

.seg-legend dt {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--nk-ink-2);
}

.seg-legend dd {
  margin: 0;
  font-family: var(--nk-font-num);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
}

.dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}

@media (prefers-reduced-motion: reduce) {
  .bar i {
    transition: none;
  }
}
</style>
