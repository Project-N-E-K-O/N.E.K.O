<template>
  <div class="commissions">
    <header v-if="!embedded" class="page-heading">
      <h1>{{ t('power.commissions.title') }}</h1>
      <p>{{ t('power.commissions.subtitle') }}</p>
    </header>

    <div class="filters">
      <select v-model="status" class="choice" :aria-label="t('power.commissions.status')" data-testid="commissions-status">
        <option value="">{{ t('power.commissions.allStatuses') }}</option>
        <option v-for="name in STATUSES" :key="name" :value="name">{{ statusName(name) }}</option>
      </select>
      <select v-model="scope" class="choice" :aria-label="t('power.commissions.project')" data-testid="commissions-project">
        <option value="">{{ t('power.commissions.allProjects') }}</option>
        <option :value="LOOSE">{{ t('power.home.loose') }}</option>
        <option v-for="name in projects" :key="name" :value="`p:${name}`">{{ name }}</option>
      </select>
      <select v-model.number="days" class="choice" :aria-label="t('power.commissions.since')" data-testid="commissions-days">
        <option :value="7">{{ t('power.commissions.days', { count: 7 }) }}</option>
        <option :value="30">{{ t('power.commissions.days', { count: 30 }) }}</option>
        <option :value="0">{{ t('power.commissions.allTime') }}</option>
      </select>
    </div>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="commissions-error" />
    <!-- Of an answer that was taken while the sentence added to it was not. Above the list: the commission may not be in it any more. -->
    <el-alert v-if="answered" :title="answered" type="warning" show-icon class="block" data-testid="commission-answer-note" @close="answered = ''" />
    <p v-if="loaded && !rows.length" class="muted pad" data-testid="commissions-empty">{{ t('power.commissions.empty') }}</p>

    <table v-if="rows.length" class="rows" data-testid="commissions-table">
      <thead>
        <tr>
          <th>{{ t('power.commissions.status') }}</th>
          <th>{{ t('power.commissions.what') }}</th>
          <th>{{ t('power.commissions.who') }}</th>
          <th>{{ t('power.commissions.project') }}</th>
          <th>{{ t('power.commissions.began') }}</th>
          <th>{{ t('power.commissions.took') }}</th>
          <th>{{ t('power.commissions.used') }}</th>
        </tr>
      </thead>
      <tbody>
        <template v-for="row in rows" :key="row.item.id">
          <tr class="row" :class="{ child: row.child, open: opened === row.item.id }" :data-commission="row.item.id" @click="toggle(row.item)">
            <td><span class="state" :class="`state--${row.item.status}`">{{ statusName(row.item.status) }}</span></td>
            <td class="what">
              <div class="what-cell">
                <button
                  type="button" class="title" :aria-expanded="opened === row.item.id" :aria-controls="`commission-detail-${row.item.id}`"
                  @click.stop="toggle(row.item)"
                >{{ row.item.title }}</button>
                <button
                  type="button" class="detail-link" :data-testid="`commission-row-detail-${row.item.id}`"
                  @click.stop="openDetail(row.item)"
                ><span class="nk-capbox">{{ t('power.commissions.openDetail') }}</span><NekoIcon :icon="iconChevRight" class="detail-link__icon" /></button>
              </div>
            </td>
            <td>{{ doer(row.item) }}</td>
            <td>{{ row.item.project || t('power.home.loose') }}</td>
            <td class="num">{{ began(row.item) }}</td>
            <td class="num">{{ formatDuration(took(row.item)) }}</td>
            <td class="num">{{ row.item.usage.tokens ? formatTokens(row.item.usage.tokens) : '' }}</td>
          </tr>
          <tr v-if="opened === row.item.id" :id="`commission-detail-${row.item.id}`" class="detail" :data-detail="row.item.id">
            <td colspan="7">
              <p v-if="row.item.result" class="text"><strong>{{ t('power.commissions.result') }}</strong> {{ row.item.result }}</p>
              <p v-if="row.item.reason && saysWhy(row.item)" class="muted">{{ t('power.commissions.reason') }} {{ row.item.reason }}</p>
              <p v-if="usage" class="muted" data-testid="commission-usage">
                {{ t('power.commissions.usage', {
                  requests: usage.commission.requests, input: formatTokens(usage.commission.input + usage.commission.cache_read + usage.commission.cache_write),
                  cached: formatTokens(usage.commission.cache_read), output: formatTokens(usage.commission.output),
                }) }}
                <template v-if="usage.limit"> · {{ t('power.usage.ofLimit', { used: formatTokens(usage.used), limit: formatTokens(usage.limit) }) }}</template>
              </p>
              <AskBox v-if="row.item.ask" :ask="row.item.ask" :busy="busy" :no-note="row.item.route === 'plugin'" :place="row.item.id" @answer="answer(row.item, $event)" />
              <div v-if="row.item.status === 'working' && row.item.route === 'task_agent'" class="say">
                <el-input v-model="sentence" :placeholder="t('power.space.familiars.say')" data-testid="commission-say" @keydown="enterKey.down" @keyup.enter="enterKey.up(() => tell(row.item))" />
                <el-button type="primary" :loading="busy === 'tell'" :disabled="!sentence.trim() || busy !== ''" data-testid="commission-send" @click="tell(row.item)">
                  {{ t('power.space.familiars.send') }}
                </el-button>
                <el-tooltip :content="t('power.space.familiars.redirectHint')" placement="top">
                  <el-button :loading="busy === 'redirect'" :disabled="!sentence.trim() || busy !== ''" data-testid="commission-redirect" @click="redirect(row.item)">
                    {{ t('power.space.familiars.redirect') }}
                  </el-button>
                </el-tooltip>
                <el-tooltip :content="t('power.space.familiars.sideAskHint')" placement="top">
                  <el-button plain :loading="busy === 'ephemeral'" :disabled="!sentence.trim() || busy !== ''" data-testid="commission-side-ask" @click="askSide(row.item)">
                    {{ t('power.space.familiars.sideAsk') }}
                  </el-button>
                </el-tooltip>
              </div>
              <div v-if="sideAnswer && sideAnswer.commissionId === row.item.id" class="side-answer" data-testid="commission-side-answer">
                <div class="side-answer-head">
                  <span class="muted">{{ t('power.space.familiars.sideAnswerLabel') }}</span>
                  <button type="button" class="side-close" :aria-label="t('common.close')" :title="t('common.close')" @click="sideAnswer = null">
                    <NekoIcon :icon="iconX" class="side-close__icon" />
                  </button>
                </div>
                <p class="text">{{ sideAnswer.text }}</p>
              </div>
              <div class="say">
                <span v-if="note" class="muted" role="status">{{ note }}</span>
                <span class="grow" />
                <el-button size="small" type="primary" plain data-testid="commission-open-detail" @click.stop="openDetail(row.item)">
                  <span class="nk-capbox">{{ t('power.commissions.openDetail') }}</span><NekoIcon :icon="iconChevRight" />
                </el-button>
                <el-button v-if="row.item.session_id" size="small" data-testid="commission-familiar" @click.stop="openFamiliar(row.item)">
                  {{ t('power.commissions.openFamiliar') }}
                </el-button>
                <el-button
                  v-if="!isOver(row.item)" size="small" :loading="busy === 'stop'" :disabled="busy !== ''"
                  data-testid="commission-stop" @click.stop="stop(row.item)"
                >{{ t('power.space.familiars.stop') }}</el-button>
              </div>
            </td>
          </tr>
        </template>
      </tbody>
    </table>
    <p v-if="more" class="muted pad" data-testid="commissions-more">{{ t('power.commissions.more') }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevRight, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useConsoleEmbedded } from '@/components/layout/consoleNav'
import { useRouter } from 'vue-router'
import {
  askEphemeralCommission, getCommissionUsage, listCommissions, listProjects, redirectCommission, stopCommission,
  tellCommission,
} from '@/api/console'
import type { CommissionRow, CommissionUsage } from '@/api/console'
import AskBox from '@/components/power/AskBox.vue'
import { answeringAs, describeAnswerError, rememberAsks, saysSomething } from '@/components/power/ask'
import type { GivenAnswer } from '@/components/power/ask'
import { sendAnswer } from '@/components/power/useAskAnswers'
import { clockTime } from '@/components/power/colony/activity'
import { describeConsoleError, formatDuration, formatTokens } from '@/components/power/powerFormat'
import { useEnterKey } from '@/utils/enterKey'

/** Everything she commissioned: what is under way, and what ended lately. */
const STATUSES = ['working', 'waiting_user', 'queued', 'resting', 'done', 'failed', 'cancelled', 'blocked']
const OVER = new Set(['done', 'failed', 'cancelled'])
const LOOSE = 'loose'
const POLL_MS = 5000
const { t, te } = useI18n()
// Under its entry's head in the console (a tab of it), the page's own heading is left out.
const embedded = useConsoleEmbedded()
const router = useRouter()
const items = ref<CommissionRow[]>([])
const more = ref(false)
const loaded = ref(false)
const error = ref('')
const status = ref('')
const scope = ref('')
const days = ref(7)
const projects = ref<string[]>([])
const opened = ref('')
const usage = ref<CommissionUsage | null>(null)
const sentence = ref('')
// Enter that picks a word of an input method is not Enter that sends.
const enterKey = useEnterKey()
// Which draft it is: another one with every change, also when the same words are typed again.
let draft = 0
watch(sentence, () => { draft += 1 }, { flush: 'sync' })
const busy = ref('')
const note = ref('')
const answered = ref('')
const sideAnswer = ref<{ commissionId: string; text: string } | null>(null)
rememberAsks()
let timer: ReturnType<typeof setTimeout> | null = null
let alive = true
let turn = 0

/** In the order they came, one that a familiar started under the one it was started for. */
const rows = computed(() => {
  const here = new Set(items.value.map(item => item.id))
  const below = new Map<string, CommissionRow[]>()
  for (const item of items.value) {
    if (item.parent_id && here.has(item.parent_id)) {
      const list = below.get(item.parent_id) ?? []
      list.push(item)
      below.set(item.parent_id, list)
    }
  }
  const made: Array<{ item: CommissionRow; child: boolean }> = []
  const add = (item: CommissionRow, child: boolean) => {
    made.push({ item, child })
    // The ones it started in the order they were started.
    for (const next of [...(below.get(item.id) ?? [])].reverse()) add(next, true)
  }
  for (const item of items.value) if (!item.parent_id || !here.has(item.parent_id)) add(item, false)
  return made
})

function statusName(name: string): string {
  const key = `power.commissions.statuses.${name}`
  return te(key) ? t(key) : name
}
const isOver = (item: CommissionRow) => OVER.has(item.status)
// Why it stopped is said of one that is stuck as well; that one can still be called off.
const saysWhy = (item: CommissionRow) => isOver(item) || item.status === 'blocked'
function doer(item: CommissionRow): string {
  if (item.session) {
    // The title it earned; the name of a project's leader (the project's); else what kind it is
    // (the name of any other is the commission's title, or its starter's with a number).
    const { kind: sessionKind, name, preset, title } = item.session
    const key = `power.home.presets.${preset}`
    const kind = te(key) ? t(key) : preset
    if (sessionKind === 'line') {
      // A member of a project: the project, then the member as its card names it, by its title or its kind
      // (its own name is the host's, made of the project's and its kind's).
      return `${item.project || name} · ${title || kind}`
    }
    return title || (sessionKind === 'project' && name) || kind
  }
  return item.plugin_id ? t('power.commissions.byPlugin', { plugin: item.plugin_id }) : ''
}
function began(item: CommissionRow): string {
  const at = item.started_at ?? item.created_at
  const date = new Date(at * 1000)
  const today = new Date().toDateString() === date.toDateString()
  return today ? clockTime(at) : `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} ${clockTime(at)}`
}
function took(item: CommissionRow): number | null {
  if (!item.started_at) return null
  return (item.ended_at ?? Date.now() / 1000) - item.started_at
}

async function load() {
  const mine = ++turn
  if (timer) clearTimeout(timer)
  timer = null
  try {
    const answer = await listCommissions({
      status: status.value ? [status.value] : undefined,
      loose: scope.value === LOOSE,
      project: scope.value.startsWith('p:') ? scope.value.slice(2) : null,
      days: days.value,
    })
    if (mine !== turn) return
    items.value = answer.commissions
    more.value = answer.more
    error.value = ''
    if (usageFailed) void readUsage()
  } catch (failure) {
    if (mine !== turn) return
    error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === turn) {
      loaded.value = true
      if (alive && !document.hidden) timer = setTimeout(() => void load(), POLL_MS)
    }
  }
}

async function toggle(item: CommissionRow) {
  note.value = ''
  sentence.value = ''
  usage.value = null
  if (opened.value === item.id) {
    opened.value = ''
    return
  }
  opened.value = item.id
}
// What the one that is open used: read when it is opened, and again whenever the list says it
// used more or stands otherwise (it went on, it ended). Of several reads the one asked for last
// holds, whichever answers first: an older answer would put back what it had used before.
let usageTurn = 0
// Whether the read asked for last failed: it is asked for again when the list is read next.
let usageFailed = false
async function readUsage() {
  const id = opened.value
  const mine = ++usageTurn
  usageFailed = false
  if (!id) return
  try {
    const answer = await getCommissionUsage(id)
    if (mine === usageTurn) usage.value = answer
  } catch {
    // Shown without what it used, until it can be read.
    if (mine === usageTurn) usageFailed = true
  }
}
watch(() => {
  const item = items.value.find(some => some.id === opened.value)
  return item ? `${item.id}:${item.status}:${item.usage.requests}:${item.usage.tokens}` : ''
}, key => {
  if (key) void readUsage()
})

async function act(name: string, work: () => Promise<unknown>, done = '', words = describeConsoleError) {
  busy.value = name
  note.value = ''
  let failed = ''
  try {
    await work()
    note.value = done
  } catch (failure) {
    failed = words(failure, t, te)
  }
  await load()
  error.value = failed
  busy.value = ''
  return !failed
}
async function tell(item: CommissionRow) {
  const text = sentence.value.trim()
  if (!text || busy.value) return
  const mine = draft
  const sent = await act('tell', () => tellCommission(item.id, text), t('power.space.familiars.sent'))
  // Only what was sent is taken away: what was typed since, for this one or another, stays.
  if (sent && draft === mine) sentence.value = ''
}
async function redirect(item: CommissionRow) {
  const text = sentence.value.trim()
  if (!text || busy.value) return
  const mine = draft
  const sent = await act('redirect', () => redirectCommission(item.id, text), t('power.space.familiars.redirected'))
  if (sent && draft === mine) sentence.value = ''
}
const describeSideAskError: typeof describeConsoleError = (failure, translate, exists) => {
  const marked = failure as { __ephemeralFailed?: boolean; detail?: string } | null
  if (marked && marked.__ephemeralFailed) {
    return marked.detail
      ? translate('power.space.familiars.sideAskFailedDetail', { detail: marked.detail })
      : translate('power.space.familiars.sideAskFailed')
  }
  return describeConsoleError(failure, translate, exists)
}

async function askSide(item: CommissionRow) {
  const text = sentence.value.trim()
  if (!text || busy.value) return
  const mine = draft
  let replyText = ''
  const ok = await act('ephemeral', async () => {
    const res = await askEphemeralCommission(item.id, text)
    const errDetail = typeof res.error === 'string' ? res.error.trim() : ''
    const trimmed = String(res.answer ?? res.text ?? '').trim()
    if (errDetail || res.cancelled || !trimmed) {
      throw { __ephemeralFailed: true, detail: errDetail }
    }
    replyText = trimmed
  }, '', describeSideAskError)
  if (ok && replyText) {
    sideAnswer.value = { commissionId: item.id, text: replyText }
    if (draft === mine) sentence.value = ''
  }
}
async function answer(item: CommissionRow, given: GivenAnswer) {
  // One answer to a question: nothing more is sent while one is on its way.
  if (!saysSomething(given) || busy.value) return
  let lost = ''
  answered.value = ''
  const took = await act(answeringAs(given), async () => { lost = await sendAnswer(item.id, given, item.ask, t) }, '', describeAnswerError)
  // The answer is in; the sentence that was to go with it was not taken.
  if (took && lost) answered.value = `${item.title}: ${lost}`
}
const stop = (item: CommissionRow) => act('stop', () => stopCommission(item.id), t('power.space.familiars.stopped'))

function openDetail(item: CommissionRow) {
  void router.push({ path: `/familiars/commissions/${encodeURIComponent(item.id)}` })
}

function openFamiliar(item: CommissionRow) {
  void router.push({ path: '/familiars/space', query: { project: item.project || undefined, familiar: item.session_id || undefined } })
}

function onVisibility() {
  if (!document.hidden && alive) void load()
}
watch([status, scope, days], () => void load())
onMounted(async () => {
  document.addEventListener('visibilitychange', onVisibility)
  void load()
  try {
    projects.value = (await listProjects()).projects.filter(project => project.status !== 'archived').map(project => project.name)
  } catch {
    // The filter offers no project then; the list itself says what went wrong.
  }
})
onBeforeUnmount(() => {
  alive = false
  document.removeEventListener('visibilitychange', onVisibility)
  if (timer) clearTimeout(timer)
})
</script>

<style scoped>
.commissions { max-width: 1200px; margin: 0 auto; padding: var(--nk-s-6); }
.page-heading { margin-bottom: 14px; }
h1 { margin: 0 0 8px; font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); }
.page-heading p { margin: 0; color: var(--nk-ink-2); line-height: 1.6; }
.filters { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.choice { appearance: none; font: 400 var(--nk-fs-sm) / 1.3 var(--nk-font); height: 32px; padding: 0 28px 0 12px; color: var(--nk-ink); background-color: var(--nk-surface-solid); background-image: linear-gradient(45deg, transparent 50%, var(--nk-ink-2) 50%), linear-gradient(135deg, var(--nk-ink-2) 50%, transparent 50%); background-position: right 13px center, right 8px center; background-size: 5px 5px, 5px 5px; background-repeat: no-repeat; border: var(--nk-stroke) solid var(--nk-edge); border-radius: var(--nk-r-ctl); cursor: pointer; transition: border-color var(--nk-t-base), box-shadow var(--nk-t-base); }
.choice:hover, .choice:focus-visible { border-color: var(--nk-primary); box-shadow: 0 0 0 4px var(--nk-primary-soft); outline: none; }
.choice option { background: var(--nk-surface-solid); color: var(--nk-ink); }
.block { margin-bottom: 12px; }
.muted { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
.pad { padding: 24px 4px; }
.rows { width: 100%; border-collapse: collapse; background: var(--nk-card); border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-card); }
.rows th, .rows td { text-align: left; padding: 9px 10px; border-top: 1px solid var(--nk-card-edge); vertical-align: top; }
.rows th { font-weight: 500; font-size: var(--nk-fs-sm); color: var(--nk-ink-2); border-top: 0; }
/* A heading keeps to one line while the table has a window wide enough for it. */
@media (min-width: 900px) { .rows th { white-space: nowrap; } }
.row { cursor: pointer; }
.row:hover, .row.open { background: var(--nk-surface-2); }
.row.child .what { padding-left: 28px; }
.what { overflow-wrap: anywhere; }
.what-cell { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.title { font: inherit; color: inherit; text-align: left; background: none; border: 0; padding: 0; cursor: pointer; overflow-wrap: anywhere; }
.detail-link { display: inline-flex; align-items: center; gap: 2px; flex: none; font: inherit; font-size: var(--nk-fs-xs); color: var(--nk-primary-ink); background: none; border: 0; padding: 0; cursor: pointer; white-space: nowrap; }
.detail-link:hover { text-decoration: underline; }
.detail-link__icon { width: 12px; height: 12px; }
.num { white-space: nowrap; font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.state { display: inline-block; padding: 0 8px; font-size: var(--nk-fs-xs); white-space: nowrap; border-radius: var(--nk-r-pill); color: var(--nk-ink-2); background: var(--nk-surface-sunken); }
.state--working { color: var(--nk-ok); background: var(--nk-ok-soft); }
.state--waiting_user { color: var(--nk-warn); background: var(--nk-warn-soft); font-weight: 500; }
.state--failed, .state--blocked { color: var(--nk-danger); background: var(--nk-danger-soft); }
.detail td { background: var(--nk-surface-2); }
.text { margin: 0 0 6px; line-height: 1.6; overflow-wrap: anywhere; }
.say { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 10px; }
.say .el-input { flex: 1; min-width: 180px; }
.say .el-button + .el-button { margin-left: 0; }
.side-answer { margin-top: 8px; padding: 8px 12px; border: 1px solid var(--nk-card-edge); border-left: 3px solid var(--nk-primary); border-radius: var(--nk-r-ctl); background: var(--nk-card); }
.side-answer-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }
.side-close { display: inline-grid; place-items: center; width: 24px; height: 24px; padding: 0; border: 0; border-radius: 50%; background: none; cursor: pointer; color: var(--nk-ink-2); }
.side-close:hover { background: var(--nk-primary-soft); color: var(--nk-ink); }
.side-close__icon { width: 16px; height: 16px; }
.grow { flex: 1; }
</style>
