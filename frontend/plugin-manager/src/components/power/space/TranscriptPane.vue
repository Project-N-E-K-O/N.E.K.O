<template>
  <section class="talk" data-testid="transcript-pane">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon data-testid="transcript-error" />
    <div v-if="unreadable" class="more">
      <p class="muted" data-testid="transcript-unreadable">{{ t(`power.transcript.${unreadable}`) }}</p>
      <span class="grow" />
      <!-- Nothing was said in it yet: there may be by now. One that runs elsewhere never has anything here. -->
      <el-button v-if="unreadable === 'empty'" size="small" :loading="loading" data-testid="transcript-latest" @click="latest">
        {{ t('power.transcript.refresh') }}
      </el-button>
    </div>
    <template v-else-if="loaded">
      <!-- Words looked for in all of it; each place found is opened whole, in its own words. -->
      <form class="search" role="search" @submit.prevent="search">
        <el-input v-model="query" size="small" clearable :placeholder="t('power.transcript.search')" data-testid="transcript-query" @clear="endSearch" />
        <el-button size="small" native-type="submit" :loading="searching" :disabled="!query.trim()" data-testid="transcript-search">
          {{ t('power.transcript.searchGo') }}
        </el-button>
        <el-button v-if="found" size="small" text data-testid="transcript-search-end" @click="endSearch">{{ t('power.transcript.searchEnd') }}</el-button>
      </form>
      <template v-if="found">
        <p class="muted" data-testid="transcript-found">
          {{ found.total ? t('power.transcript.found', { count: found.total }) : t('power.transcript.foundNone') }}
          <template v-if="found.total > found.hits.length"> {{ t('power.transcript.foundShown', { count: found.hits.length }) }}</template>
          <template v-if="!found.whole"> {{ t('power.transcript.foundPart') }}</template>
        </p>
        <article v-for="hit in found.hits" :key="hit.at" class="hit" :data-hit="hit.at">
          <header>
            <span class="who">{{ who({ role: hit.role, tool: hit.tool, failed: false }) }}</span>
            <time v-if="hit.time" class="muted">{{ clockTime(hit.time, true) }}</time>
            <span class="grow" />
            <el-button size="small" :disabled="searching" :loading="openingHit === hit.at" :data-hit-open="hit.at" @click="openHit(hit.at)">
              {{ shownHit === hit.at ? t('power.transcript.hitClose') : t('power.transcript.hitOpen') }}
            </el-button>
          </header>
          <p v-if="shownHit !== hit.at" class="text">{{ hit.excerpt }}</p>
          <template v-else-if="hitEntry">
            <!-- Cut where it is too long to show whole: where the words were found is said all the same. -->
            <template v-if="hitEntry.cut || hitEntry.calls.some(call => call.cut)">
              <p class="muted" data-testid="transcript-hit-cut">{{ t('power.transcript.hitCut') }}</p>
              <p class="text">{{ hit.excerpt }}</p>
            </template>
            <p v-if="hitEntry.text" class="text">{{ hitEntry.text }}</p>
            <details v-for="(call, index) in hitEntry.calls" :key="index" class="call">
              <summary><NekoIcon :icon="iconChevDown" class="call__chev" />{{ t('power.transcript.calls', { tool: call.name }) }}</summary>
              <pre>{{ call.arguments }}</pre>
            </details>
          </template>
        </article>
      </template>
      <template v-else>
      <div class="more">
        <el-button v-if="before !== null" size="small" :loading="loading" data-testid="transcript-earlier" @click="earlier">
          {{ t('power.transcript.earlier') }}
        </el-button>
        <span v-else-if="entries.length" class="muted">{{ t('power.transcript.beginning') }}</span>
        <span class="grow" />
        <el-button size="small" :loading="loading" data-testid="transcript-latest" @click="latest">{{ t('power.transcript.refresh') }}</el-button>
      </div>
      <p v-if="!entries.length && !error" class="muted">{{ t('power.transcript.nothing') }}</p>
      <article v-for="entry in entries" :key="entry.at" class="entry" :class="`entry--${entry.role}`" :data-entry="entry.at" :data-role="entry.role">
        <!-- What the host told it by itself is part of the record, and folded: it is not what anyone said. -->
        <details v-if="entry.role === 'notice'" class="call">
          <summary><NekoIcon :icon="iconChevDown" class="call__chev" />{{ who(entry) }}<template v-if="entry.tool"> · {{ entry.tool }}</template></summary>
          <pre>{{ entry.text }}</pre>
        </details>
        <template v-else>
          <header>
            <span class="who">{{ who(entry) }}</span>
            <time v-if="entry.time" class="muted">{{ clockTime(entry.time, true) }}</time>
          </header>
          <p v-if="entry.text" class="text">{{ entry.text }}</p>
        </template>
        <p v-if="entry.pictures" class="muted">{{ t('power.transcript.pictures', { count: entry.pictures }) }}</p>
        <details v-for="(call, index) in entry.calls" :key="index" class="call">
          <summary><NekoIcon :icon="iconChevDown" class="call__chev" />{{ t('power.transcript.calls', { tool: call.name }) }}</summary>
          <pre>{{ call.arguments }}</pre>
        </details>
        <el-button
          v-if="entry.cut || entry.calls.some(call => call.cut)"
          size="small" :disabled="loading || searching" :loading="openingEntries.has(entry.at)" :data-whole="entry.at" @click="open(entry)"
        >{{ t('power.transcript.whole') }}</el-button>
      </article>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getTranscript, searchTranscript } from '@/api/console'
import type { TranscriptEntry, TranscriptPage, TranscriptSearch } from '@/api/console'
import { clockTime } from '../colony/activity'
import { describeConsoleError } from '../powerFormat'

/** What was said in the session of one familiar, the last of it first; earlier pages are read when asked for. */
const props = defineProps<{ sessionId: string }>()
const { t, te } = useI18n()
const entries = ref<TranscriptEntry[]>([])
const before = ref<number | null>(null)
const loaded = ref(false)
const loading = ref(false)
const openingEntries = ref(new Set<number>())
const openingHit = ref<number | null>(null)
const unreadable = ref('')
const error = ref('')
let turn = 0

// What was looked for, what was found, and the place found that is open whole.
const query = ref('')
const searching = ref(false)
const found = ref<TranscriptSearch | null>(null)
const shownHit = ref<number | null>(null)
const hitEntry = ref<TranscriptEntry | null>(null)
let openTurn = 0

function cancelOpening() {
  ++openTurn
  openingEntries.value.clear()
  openingHit.value = null
}

// Both operations replace the view. A page and a search can be in flight together.
function beginView(kind: 'page' | 'search') {
  cancelOpening()
  loading.value = kind === 'page'
  searching.value = kind === 'search'
  return ++turn
}

function who(entry: Pick<TranscriptEntry, 'role' | 'tool' | 'failed'>): string {
  if (entry.role === 'tool_result') {
    return t(entry.failed ? 'power.transcript.roles.tool_failed' : 'power.transcript.roles.tool_result', { tool: entry.tool || '' })
  }
  const key = `power.transcript.roles.${entry.role}`
  return te(key) ? t(key) : entry.role
}

// The record can move or be cleared between a page, a search and opening one result.
function showUnavailable(page: Pick<TranscriptPage, 'readable' | 'reason'>): boolean {
  if (page.readable !== false) return false
  endSearch()
  unreadable.value = page.reason === 'dsh' ? 'inDsh' : page.reason === 'other_runtime' ? 'inOtherRuntime' : 'empty'
  entries.value = []
  before.value = null
  error.value = ''
  return true
}

async function read(from: number | null): Promise<void> {
  const mine = beginView('page')
  try {
    const page = await getTranscript(props.sessionId, { before: from })
    if (mine !== turn) return
    error.value = ''
    if (showUnavailable(page)) return
    unreadable.value = ''
    // The page before the ones shown goes above them.
    entries.value = from === null ? page.entries : [...page.entries, ...entries.value]
    before.value = page.before
  } catch (failure) {
    if (mine !== turn) return
    error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === turn) {
      loading.value = false
      loaded.value = true
    }
  }
}
const latest = () => read(null)
const earlier = () => (before.value === null ? Promise.resolve() : read(before.value))

/** Read one entry whole and put it in the place of the cut one. */
async function open(entry: TranscriptEntry) {
  if (loading.value || searching.value || openingEntries.value.has(entry.at)) return
  const view = turn
  const mine = ++openTurn
  openingEntries.value.add(entry.at)
  try {
    const page = await getTranscript(props.sessionId, { at: entry.at })
    if (view !== turn) return
    // Distinct entries can finish independently. Only the latest may change pane-wide state.
    if (mine === openTurn) {
      if (showUnavailable(page)) return
      error.value = ''
    }
    const whole = page.readable && page.entries[0]
    if (whole) entries.value = entries.value.map(item => (item === entry ? whole : item))
  } catch (failure) {
    if (mine === openTurn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (view === turn) openingEntries.value.delete(entry.at)
  }
}

async function search() {
  const words = query.value.trim()
  if (!words) return
  const mine = beginView('search')
  try {
    const answer = await searchTranscript(props.sessionId, words)
    if (mine !== turn || showUnavailable(answer)) return
    found.value = answer
    shownHit.value = null
    hitEntry.value = null
    error.value = ''
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === turn) searching.value = false
  }
}

function endSearch() {
  // Clearing typed text alone must not cancel a page that is still loading.
  if (searching.value) ++turn
  if (searching.value || found.value) cancelOpening()
  searching.value = false
  found.value = null
  shownHit.value = null
  hitEntry.value = null
  query.value = ''
}

/** Show one place found whole, where it was said; asked again, fold it back to its line. */
async function openHit(at: number) {
  if (searching.value) return
  if (shownHit.value === at) {
    cancelOpening()
    shownHit.value = null
    hitEntry.value = null
    return
  }
  // Another familiar ends the search, and what it found with it.
  const mine = ++openTurn
  openingHit.value = at
  try {
    const page = await getTranscript(props.sessionId, { at })
    if (mine !== openTurn || showUnavailable(page)) return
    hitEntry.value = page.entries[0] ?? null
    shownHit.value = hitEntry.value ? at : null
    error.value = ''
  } catch (failure) {
    if (mine === openTurn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === openTurn) openingHit.value = null
  }
}

watch(() => props.sessionId, () => {
  // Another familiar: nothing of the one before stays, neither why that one could not be read.
  endSearch()
  entries.value = []
  before.value = null
  loaded.value = false
  unreadable.value = ''
  error.value = ''
  void latest()
}, { immediate: true })
</script>

<style scoped>
.talk {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}

.search {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.search .el-input {
  flex: 1 1 200px;
  max-width: 340px;
  min-width: 0;
}

.search .el-button + .el-button {
  margin-left: 0;
}

.hit {
  padding: var(--nk-s-2) var(--nk-s-3);
  border-left: 3px solid var(--nk-primary);
  border-radius: 0 var(--nk-r-row) var(--nk-r-row) 0;
  background: var(--nk-surface-2);
}

.hit header {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  align-items: baseline;
}

.more {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.grow {
  flex: 1;
}

.muted {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

time.muted {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-3);
}

.entry {
  max-width: 88%;
  padding: var(--nk-s-3) var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-2);
}

.entry--user {
  align-self: flex-end;
  background: var(--nk-primary-soft);
}

.entry--tool_result,
.entry--notice,
.entry--summary {
  max-width: 100%;
  background: transparent;
  border-left: 2px solid var(--nk-line);
  border-radius: 0;
  padding: var(--nk-s-1) var(--nk-s-3);
}

.entry header {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  align-items: baseline;
}

.who {
  font: var(--nk-type-note);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.text {
  margin: var(--nk-s-1) 0 0;
  font-size: var(--nk-fs-sm);
  line-height: 1.65;
  color: var(--nk-ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.entry--tool_result .text {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  line-height: 1.6;
  letter-spacing: 0;
  max-height: 240px;
  overflow: auto;
}

.call {
  margin-top: var(--nk-s-1);
}

.call summary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  list-style: none;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  border-radius: var(--nk-r-mark);
}

.call summary::-webkit-details-marker {
  display: none;
}

.call__chev {
  width: 12px;
  height: 12px;
  flex: none;
  color: var(--nk-ink-3);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-fast) var(--nk-ease);
}

.call[open] > summary > .call__chev {
  transform: none;
}

.call summary:hover {
  color: var(--nk-ink);
}

.call summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

.call pre {
  margin: var(--nk-s-1) 0;
  padding: var(--nk-s-2) var(--nk-s-3);
  max-height: 240px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  line-height: 1.6;
  letter-spacing: 0;
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
}

@media (max-width: 640px) {
  .entry {
    max-width: 100%;
  }
}

@media (prefers-reduced-motion: reduce) {
  .call__chev {
    transition: none;
  }
}
</style>
