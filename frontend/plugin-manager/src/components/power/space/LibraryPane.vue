<template>
  <!-- Also while only what came of a recall is left to say: the last one of them is gone from the list by then. -->
  <section v-if="error || shelved.length || said" class="library nk-card" data-testid="library-pane">
    <header class="library__head">
      <h4>
        <span>{{ t('power.space.library.title') }}</span>
        <small v-if="total" class="library__count">{{ total }}</small>
      </h4>
      <p class="muted">{{ t('power.space.library.hint') }}</p>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="library-error" />
    <ul v-if="shelved.length" class="rows">
      <li v-for="item in shelved" :key="item.session_id" :data-shelved="item.session_id" :class="{ chosen: item.session_id === selectedId }">
        <button type="button" class="who" data-testid="library-open" @click="emit('select', item.session_id)">
          <strong class="who__name">{{ item.name }} <LevelBadge v-if="item.level" :level="item.level" /></strong>
          <span class="who__sub">{{ kindOf(item) }}<template v-if="item.duty"> · {{ item.duty }}</template></span>
        </button>
        <div class="row-meta">
          <span class="why" :class="item.shelved" data-testid="library-why">{{ t(`power.space.library.why.${item.shelved === 'dismissed' ? 'dismissed' : 'idle'}`) }}</span>
          <span class="meta-sep" aria-hidden="true">·</span>
          <span class="fact">{{ t('power.space.library.since', { when: day(item.since) }) }}</span>
          <span class="meta-sep" aria-hidden="true">·</span>
          <span class="fact fact--num">{{ t('power.space.library.done', { count: item.done }) }}</span>
        </div>
        <el-button size="small" type="primary" plain :disabled="busy !== ''" data-testid="library-recall" @click="ask(item)">{{ t('power.space.library.recall') }}</el-button>
      </li>
    </ul>
    <el-button v-if="shelved.length < total" size="small" class="library__more" :loading="busy === 'more'" data-testid="library-more" @click="more">
      {{ t('power.space.library.more') }}
    </el-button>
    <p v-if="said" class="library__said" role="status" data-testid="library-said">{{ said }}</p>

    <el-dialog v-model="recalling" :title="t('power.space.library.recallTitle', { name: chosen?.name ?? '' })" width="480px">
      <p class="muted dialog-hint">{{ t('power.space.library.recallHint') }}</p>
      <!-- A leader goes back to lead its own project, and nowhere else. -->
      <p v-if="chosen?.kind === 'project'" class="muted dialog-hint" data-testid="recall-leader">{{ t('power.space.library.recallLeader') }}</p>
      <el-form v-else-if="chosen?.kind !== 'dialogue'" label-position="top" @submit.prevent>
        <el-form-item :label="t('power.space.library.recallWhere')">
          <el-select v-model="where" data-testid="recall-where" :loading="!projectsRead">
            <el-option :label="t('power.space.library.recallHere')" value="" />
            <el-option v-for="name in others" :key="name" :label="t('power.space.library.recallTo', { project: name })" :value="name" />
          </el-select>
          <p v-if="where" class="muted move-hint" data-testid="recall-moves">{{ t('power.space.library.recallMoves') }}</p>
        </el-form-item>
      </el-form>
      <el-alert v-if="recallError" :title="recallError" type="error" :closable="false" show-icon data-testid="recall-error" />
      <template #footer>
        <el-button text @click="recalling = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy === 'recall'" data-testid="recall-confirm" @click="recall">{{ t('power.space.library.recall') }}</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { consoleErrorCode, getLibrary, listProjects, recallFamiliar } from '@/api/console'
import type { ShelvedFamiliar } from '@/api/console'
import LevelBadge from '../LevelBadge.vue'
import { describeConsoleError } from '../powerFormat'

/**
 * The familiars of a project (or, with `project` null, those that belong to none) that take no
 * work any more: dismissed by the user, or out of use for long. Each can be recalled, where it
 * was or into another project. Nothing is shown while there are none.
 */
const props = defineProps<{ project: string | null; selectedId?: string; refresh?: unknown }>()
const emit = defineEmits<{ select: [id: string]; recalled: [id: string] }>()
const { t, te } = useI18n()
const shelved = ref<ShelvedFamiliar[]>([])
const total = ref(0)
const error = ref('')
const said = ref('')
const busy = ref('')
const recalling = ref(false)
const recallError = ref('')
const chosen = ref<ShelvedFamiliar | null>(null)
// Where it is recalled to: empty for where it was, else the name of another project.
const where = ref('')
const projects = ref<string[]>([])
const projectsRead = ref(false)
let turn = 0
// How many of them whoever looks asked to see: a page, and one more with each "more".
let wanted = 0

const others = computed(() => projects.value.filter(name => name !== chosen.value?.project))

function kindOf(item: ShelvedFamiliar): string {
  const key = `power.home.presets.${item.preset}`
  return item.title || (te(key) ? t(key) : item.label || item.preset)
}
const day = (seconds: number) => new Date(seconds * 1000).toLocaleDateString()

/** Why it was not recalled, in the words for recalling where the pages have some for the code. */
function describe(failure: unknown): string {
  const code = consoleErrorCode(failure)
  return code && te(`power.errors.recall_${code}`) ? t(`power.errors.recall_${code}`) : describeConsoleError(failure, t, te)
}

const PAGE = 50
// As many as the host hands over at once at most (`LIBRARY_PAGE_MAX_ROWS`).
const REFRESH_PAGE = 200

async function load() {
  const mine = ++turn
  // As many as are shown, read anew: one that was recalled or dismissed meanwhile is among them or
  // not. In pages the host hands over whole: asked for more than it gives at once, it would give
  // that many and no more, and the rest that were shown would be gone.
  // Also the page that was asked for and is not here yet: its answer is not taken once this
  // began (it is of the list as it was), and whoever asked for it would see no more otherwise.
  const shown = Math.max(shelved.value.length, wanted, PAGE)
  try {
    const read: ShelvedFamiliar[] = []
    let all = 0
    for (;;) {
      const answer = await getLibrary(props.project, read.length, Math.min(shown - read.length, REFRESH_PAGE))
      if (mine !== turn) return
      all = answer.total
      const known = new Set(read.map(item => item.session_id))
      const fresh = answer.familiars.filter(item => !known.has(item.session_id))
      read.push(...fresh)
      if (!fresh.length || read.length >= shown || read.length >= all) break
    }
    shelved.value = read
    total.value = all
    error.value = ''
  } catch (failure) {
    if (mine !== turn) return
    error.value = describeConsoleError(failure, t, te)
  }
}

async function more() {
  const mine = ++turn
  wanted = shelved.value.length + PAGE
  busy.value = 'more'
  try {
    const answer = await getLibrary(props.project, shelved.value.length, PAGE)
    if (mine === turn) {
      const known = new Set(shelved.value.map(item => item.session_id))
      shelved.value = [...shelved.value, ...answer.familiars.filter(item => !known.has(item.session_id))]
      total.value = answer.total
    }
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  }
  busy.value = ''
}

async function ask(item: ShelvedFamiliar) {
  chosen.value = item
  where.value = ''
  recallError.value = ''
  said.value = ''
  recalling.value = true
  projectsRead.value = false
  try {
    const read = (await listProjects()).projects
    // (An archived project takes no members.)
    if (chosen.value === item) projects.value = read.filter(project => !project.archive_year).map(project => project.name)
  } catch {
    // Not read: it can be recalled where it was all the same.
    if (chosen.value === item) projects.value = []
  }
  if (chosen.value === item) projectsRead.value = true
}

async function recall() {
  const item = chosen.value
  if (!item || busy.value) return
  busy.value = 'recall'
  recallError.value = ''
  // Where it is recalled to, as it stood when this was asked: what is chosen in the dialog
  // meanwhile is not what the answer is about.
  const target = where.value
  // And whose library this was: another project may be shown by the time the answer is here.
  const project = props.project
  try {
    const answer = await recallFamiliar(item.session_id, target || undefined)
    if (props.project !== project) {
      // It was recalled all the same. Nothing of it is said or chosen among the familiars of
      // the project shown now, whose library is read on its own.
      busy.value = ''
      return
    }
    recalling.value = false
    // (It took work as it stood, recalled from elsewhere meanwhile: nothing came back just now.)
    const came = !answer.changed ? 'recalledAlready' : answer.anew ? 'recalledAnew' : 'recalled'
    said.value = t(`power.space.library.${came}`, { name: item.name })
    await load()
    // Into another project it is not among the familiars shown here; nor is it once another
    // project is shown, which may be so by the time the list was read again.
    if (!target && props.project === project) emit('recalled', answer.session_id)
  } catch (failure) {
    // (Why it was not, for the dialog it was asked in: that one is closed when another project is shown.)
    if (props.project === project) recallError.value = describe(failure)
  }
  busy.value = ''
}

// Another project: none of the one before stay, read or not. The board moved on: read again.
watch(() => [props.project, props.refresh], ([project], before) => {
  if (before && project !== before[0]) {
    wanted = 0
    shelved.value = []
    total.value = 0
    error.value = ''
    said.value = ''
    recalling.value = false
  }
  void load()
}, { immediate: true })
</script>

<style scoped>
.library {
  margin-top: var(--nk-s-4);
  padding: var(--nk-s-4) var(--nk-s-5);
}

.library__head {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-bottom: var(--nk-s-3);
}

.library h4 {
  margin: 0;
  display: inline-flex;
  align-items: baseline;
  gap: var(--nk-s-2);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.library__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-3);
}

.muted {
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
  margin: 0;
}

.dialog-hint {
  margin-bottom: var(--nk-s-3);
}

.move-hint {
  margin-top: var(--nk-s-1);
}

/* ── Hairline-divided shelved rows (zero card-in-card boxes, zero pills) ── */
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
  gap: var(--nk-s-2) var(--nk-s-4);
  padding: var(--nk-s-3) var(--nk-s-2);
  border-bottom: 1px solid var(--nk-line);
  border-radius: 0;
  transition: background-color var(--nk-t-fast) var(--nk-ease), box-shadow var(--nk-t-fast) var(--nk-ease);
}

.rows li:hover {
  background: var(--nk-primary-soft);
}

.rows li.chosen {
  background: var(--nk-primary-soft);
  box-shadow: inset 3px 0 0 var(--nk-primary);
}

.who {
  flex: 1 1 180px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  font: inherit;
  color: inherit;
  text-align: left;
  background: transparent;
  border: 0;
  padding: 0;
  cursor: pointer;
}

.who:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.who__name {
  font-weight: 500;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.who__sub {
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-meta {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.why {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  color: var(--nk-ink-2);
  white-space: nowrap;
}

.why::before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--nk-ink-3);
  flex-shrink: 0;
}

.why.dismissed {
  color: var(--nk-warn);
}

.why.dismissed::before {
  background: var(--nk-warn);
}

.meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.fact {
  white-space: nowrap;
  color: var(--nk-ink-3);
}

.fact--num {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
}

.library__more {
  margin-top: var(--nk-s-3);
}

.library__said {
  margin: var(--nk-s-2) 0 0;
  color: var(--nk-primary-ink);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.block {
  margin: var(--nk-s-2) 0;
}

@media (prefers-reduced-motion: reduce) {
  .rows li {
    transition: none;
  }
}
</style>
