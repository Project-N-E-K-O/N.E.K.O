<template>
  <section class="resume" data-testid="resume-pane">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon data-testid="resume-error" />
    <!-- One another familiar started, or a copy, that is off the board: it has no record of its own. -->
    <p v-if="none" class="muted" data-testid="resume-none">{{ t('power.space.resume.none') }}</p>
    <template v-if="resume">
      <GrowthPane v-if="resume.growth" :growth="resume.growth" />
      <dl class="tiles" data-testid="resume-counts">
        <div v-for="name in COUNTS" :key="name" class="tile" :data-count="name">
          <dt>{{ t(`power.space.resume.counts.${name}`) }}</dt><dd>{{ resume.counts[name].toLocaleString() }}</dd>
        </div>
        <div class="tile"><dt>{{ t('power.usage.total') }}</dt><dd>{{ formatTokens(resume.usage.tokens) }}</dd></div>
      </dl>

      <template v-if="resume.projects.length">
        <h4>{{ t('power.space.resume.projects') }}</h4>
        <ul class="rows" data-testid="resume-projects">
          <li v-for="item in resume.projects" :key="item.project ?? ''">
            <strong class="row-title">{{ item.project ?? t('power.space.resume.noProject') }}</strong>
            <span v-if="item.archived" class="meta-flag">{{ t('power.space.resume.archived') }}</span>
            <span class="grow" />
            <span class="muted num">{{ t('power.space.resume.projectDone', { done: item.done, all: item.commissions }) }}</span>
            <span class="muted num">{{ day(item.first_at) }} – {{ day(item.last_at) }}</span>
          </li>
        </ul>
      </template>

      <h4>{{ t('power.space.resume.jobs') }}</h4>
      <p v-if="!jobs.length" class="muted" data-testid="resume-empty">{{ t('power.space.resume.empty') }}</p>
      <ul v-else class="rows jobs" data-testid="resume-jobs">
        <li v-for="job in jobs" :key="job.id" :data-job="job.id">
          <div class="line">
            <strong class="row-title">{{ job.title }}</strong>
            <span class="job-status" :class="job.status">{{ statusName(job.status) }}</span>
            <span class="grow" />
            <span class="muted num">{{ job.project ?? t('power.space.resume.noProject') }} · {{ day(job.ended_at ?? job.created_at) }}</span>
          </div>
          <p v-if="job.result" class="muted">{{ job.result }}</p>
        </li>
      </ul>
      <el-button v-if="more" size="small" class="resume-more" :loading="loadingMore" :disabled="refreshing" data-testid="resume-more" @click="older">
        {{ t('power.space.resume.more') }}
      </el-button>

      <template v-if="resume.events.length">
        <h4>{{ t('power.space.resume.events') }}</h4>
        <ul class="rows events" data-testid="resume-events">
          <li v-for="(event, index) in resume.events" :key="index" :data-event="event.kind">
            <span>{{ eventLine(event) }}</span>
            <span class="grow" />
            <span class="muted num">{{ day(event.at) }}</span>
          </li>
        </ul>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { consoleErrorCode, getResume } from '@/api/console'
import type { FamiliarResume, ResumeEvent, ResumeJob } from '@/api/console'
import { describeConsoleError, formatTokens } from '../powerFormat'
import GrowthPane from './GrowthPane.vue'

/**
 * What one familiar has done so far: how many things it was given and how they ended, the projects
 * they were of, the things themselves, and what became of the familiar (its kind changed, it was
 * dismissed, it was recalled). Put together by the host from what is on record; no model is asked.
 */
const props = defineProps<{ sessionId: string; refresh?: unknown }>()
const { t, te } = useI18n()
const COUNTS = ['done', 'failed', 'cancelled', 'blocked', 'under_way'] as const
const resume = ref<FamiliarResume | null>(null)
// The things it was given, the newest first: the first page, and the older ones read after it.
const jobs = ref<ResumeJob[]>([])
const more = ref(false)
const next = ref<number | null>(null)
const loadingMore = ref(false)
const error = ref('')
// It has no record of its own: said so, and not as something that went wrong.
const none = ref(false)
// It is being read anew: no older page is asked for meanwhile, which the reading would not know of.
const refreshing = ref(false)
let turn = 0

const day = (seconds: number | null | undefined) => (seconds ? new Date(seconds * 1000).toLocaleDateString() : '')
function statusName(status: string): string {
  const key = `power.commissions.statuses.${status}`
  return te(key) ? t(key) : status
}
function kindName(preset: unknown): string {
  const key = `power.home.presets.${String(preset ?? '')}`
  return te(key) ? t(key) : String(preset ?? '')
}
/** What became of it, in a line; the kind itself where the page has no words for it. */
function eventLine(event: ResumeEvent): string {
  const detail = event.detail ?? {}
  if (event.kind === 'duty_changed') {
    return t('power.space.resume.kinds.duty_changed', { from: kindName(detail.from), to: kindName(detail.to) })
  }
  if (event.kind === 'recalled' && detail.project && detail.project !== detail.from_project) {
    return t('power.space.resume.kinds.recalled_to', { project: String(detail.project) })
  }
  if (event.kind === 'model_set') {
    // Set to a slot of the model panel, or taken away again: it goes by its kind then.
    return detail.to ? t('power.space.resume.kinds.model_set', { slot: String(detail.to) }) : t('power.space.resume.kinds.model_cleared')
  }
  if (event.kind === 'level_up') {
    return t('power.space.resume.kinds.level_up', { level: Number(detail.level ?? 0) })
  }
  if (event.kind === 'merged') {
    // Another member of its project was merged into it: what that one did is among what is listed here.
    return t('power.space.resume.kinds.merged', { name: String(detail.name ?? '') })
  }
  const key = `power.space.resume.kinds.${event.kind}`
  return te(key) ? t(key) : event.kind
}

async function load() {
  const mine = ++turn
  // As many as are shown are read anew, page by page: a thing of an older page that ended
  // meanwhile is shown as it stands now, like the counts above it.
  // (An older page asked for just now is this reading's to bring: what that one comes back
  // with is not taken, being of the reading before.)
  const shown = jobs.value.length + (loadingMore.value ? 1 : 0)
  refreshing.value = true
  try {
    const first = await getResume(props.sessionId)
    if (mine !== turn) return
    let page = first
    const read = [...first.jobs]
    while (read.length < shown && page.more && page.next !== null) {
      page = await getResume(props.sessionId, page.next)
      if (mine !== turn) return
      const known = new Set(read.map(job => job.id))
      const fresh = page.jobs.filter(job => !known.has(job.id))
      if (!fresh.length) break
      read.push(...fresh)
    }
    resume.value = first
    jobs.value = read
    more.value = page.more
    next.value = page.next
    none.value = false
    error.value = ''
  } catch (failure) {
    if (mine !== turn) return
    if (consoleErrorCode(failure) === 'no_familiar') {
      resume.value = null
      jobs.value = []
      none.value = true
      error.value = ''
      return
    }
    error.value = describeConsoleError(failure, t, te)
  } finally {
    // (A later reading is under way where this is not the latest: it says when it is done.)
    if (mine === turn) refreshing.value = false
  }
}

async function older() {
  if (next.value === null || loadingMore.value || refreshing.value) return
  const mine = turn
  loadingMore.value = true
  try {
    const answer = await getResume(props.sessionId, next.value)
    if (mine === turn) {
      const known = new Set(jobs.value.map(job => job.id))
      jobs.value = [...jobs.value, ...answer.jobs.filter(job => !known.has(job.id))]
      more.value = answer.more
      next.value = answer.next
    }
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  }
  loadingMore.value = false
}

// Another familiar: none of the one before stay, read or not. Its work moved on: read again.
watch(() => [props.sessionId, props.refresh], ([sessionId], before) => {
  if (before && sessionId !== before[0]) {
    resume.value = null
    jobs.value = []
    more.value = false
    next.value = null
    error.value = ''
    none.value = false
  }
  void load()
}, { immediate: true })
</script>

<style scoped>
.resume h4 {
  margin: var(--nk-s-4) 0 var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: calc(var(--nk-ls, 1) * .12em);
  font-weight: 500;
  color: var(--nk-ink-3);
}

.muted {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.num {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}

/* ── Unified hairline-divided KPI strip (zero individual boxed tiles) ── */
.tiles {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
  margin: 0;
  padding: var(--nk-s-2) 0;
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
}

.tile {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--nk-s-2) var(--nk-s-3);
}

.tile + .tile::before {
  content: "";
  position: absolute;
  inset: var(--nk-s-2) auto var(--nk-s-2) 0;
  width: 1px;
  background: var(--nk-line);
}

.tile dt {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.tile dd {
  margin: 0;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xl);
  font-weight: 500;
  line-height: 1.15;
  color: var(--nk-ink);
}

/* ── Hairline-divided ledger lists (zero per-row borders, zero pills) ── */
.rows {
  list-style: none;
  margin: 0;
  padding: 0;
  border-top: 1px solid var(--nk-line);
}

.rows li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-1) var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-1);
  border-bottom: 1px solid var(--nk-line);
  font-size: var(--nk-fs-sm);
}

.rows.jobs li {
  flex-direction: column;
  align-items: stretch;
  gap: var(--nk-s-1);
}

.rows.events li {
  border-bottom-style: dashed;
}

.row-title {
  font-weight: 500;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-1) var(--nk-s-3);
}

.grow {
  flex: 1;
}

.meta-flag {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.meta-flag::before {
  content: "·";
  margin-right: var(--nk-s-2);
}

.job-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  color: var(--nk-ink-2);
  white-space: nowrap;
}

.job-status::before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--nk-ink-3);
  flex-shrink: 0;
}

.job-status.done {
  color: var(--nk-ok);
}

.job-status.done::before {
  background: var(--nk-ok);
}

.job-status.failed,
.job-status.blocked {
  color: var(--nk-danger);
}

.job-status.failed::before,
.job-status.blocked::before {
  background: var(--nk-danger);
}

.job-status.working {
  color: var(--nk-primary-ink);
}

.job-status.working::before {
  background: var(--nk-primary);
}

.resume-more {
  margin-top: var(--nk-s-3);
}
</style>
