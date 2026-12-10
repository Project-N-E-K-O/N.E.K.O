<template>
  <div class="familiar-space">
    <header v-if="!embedded" class="page-heading">
      <h1 class="page-heading__title">
        <span class="nk-capbox">{{ t('power.space.title') }}</span>
      </h1>
      <p class="page-heading__sub">{{ t('power.space.subtitle') }}</p>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <el-alert v-if="strayError" :title="strayError" type="warning" :closable="false" show-icon class="block" data-testid="stray-error" />

    <div class="layout">
      <nav v-loading="loading" class="scopes nk-card" :aria-label="t('power.space.title')">
        <div class="scope-section">
          <div class="scope-items">
            <button
              type="button"
              class="scope"
              :class="{ on: !selected && !selectedStray && !strayUnresolved && !archivedHome }"
              :aria-current="!selected && !selectedStray && !strayUnresolved && !archivedHome ? 'page' : undefined"
              data-scope=""
              @click="choose(null)"
            >
              <span class="name">{{ t('power.space.global') }}</span>
              <small>{{ t('power.space.globalHint') }}</small>
            </button>
          </div>
        </div>

        <div class="scope-section scope-section--divided">
          <div class="group">{{ t('power.space.projects') }}</div>
          <p v-if="!loading && !active.length" class="muted pad">{{ t('power.space.noProjects') }}</p>
          <div v-else class="scope-items">
            <button
              v-for="project in active"
              :key="project.name"
              type="button"
              class="scope"
              :class="{ on: isSelected(project) }"
              :aria-current="isSelected(project) ? 'page' : undefined"
              :data-scope="project.name"
              @click="choose(project)"
            >
              <span class="name">{{ project.name }}</span>
              <small>{{ t('power.space.commissions', { count: project.commissions }) }}</small>
            </button>
          </div>
        </div>

        <div v-if="strayTopics.length" class="scope-section scope-section--divided">
          <div class="group">{{ t('power.space.strayTopics') }}</div>
          <div class="scope-items">
            <button
              v-for="item in strayTopics"
              :key="item.scope"
              type="button"
              class="scope"
              :class="{ on: selectedStray?.scope === item.scope }"
              :aria-current="selectedStray?.scope === item.scope ? 'page' : undefined"
              :data-scope="item.scope"
              @click="chooseStray(item)"
            >
              <span class="name">{{ strayLabel(item) }}</span>
              <small>{{ t('power.space.strayEntries', { count: item.entries }) }}</small>
            </button>
          </div>
        </div>

        <div v-if="archived.length" class="scope-section scope-section--divided">
          <div class="group">{{ t('power.space.archived') }}</div>
          <div class="scope-items">
            <button
              v-for="project in archived"
              :key="`${project.archive_year}/${project.directory || project.name}`"
              type="button"
              class="scope"
              :class="{ on: isSelected(project) }"
              :aria-current="isSelected(project) ? 'page' : undefined"
              :data-scope="`${project.archive_year}/${project.directory || project.name}`"
              @click="choose(project)"
            >
              <span class="name">{{ project.name }}</span>
              <small>{{ t('power.space.archivedIn', { year: project.archive_year }) }}</small>
            </button>
          </div>
        </div>
      </nav>

      <div class="body">
        <section v-if="selected" class="project nk-card" data-testid="space-project">
          <div class="project__head">
            <h2><span class="nk-capbox">{{ selected.name }}</span></h2>
            <p v-if="selected.description" class="project__desc">{{ selected.description }}</p>
          </div>
          <dl class="space-kv">
            <div class="space-kv__row">
              <dt class="space-kv__key">{{ t('power.space.workdir') }}</dt>
              <dd class="space-kv__val" :class="{ 'space-kv__val--mono': Boolean(selected.workdir) }">
                {{ selected.workdir || t('power.space.workdirDefault') }}
              </dd>
              <div v-if="!isArchived" class="space-kv__act">
                <el-button size="small" data-testid="workdir-change" @click="askWorkdir">
                  {{ t('power.space.workdirChange') }}
                </el-button>
              </div>
            </div>
            <ProjectPRDelivery
              v-if="!isArchived"
              :key="selected.name"
              :project="selected"
              :saving="savingDeliveries.has(selected.name)"
              :save-delivery="saveDelivery"
            />
          </dl>
        </section>
        <section v-else-if="selectedStray" class="project nk-card" data-testid="space-stray-topic">
          <div class="project__head">
            <h2><span class="nk-capbox">{{ strayLabel(selectedStray) }}</span></h2>
            <p v-if="selectedStray.summary" class="project__desc">{{ selectedStray.summary }}</p>
          </div>
        </section>

        <el-dialog
          v-model="changing"
          :title="t('power.space.workdirTitle', { project: selected?.name ?? '' })"
          width="560px"
        >
          <p class="muted">{{ t('power.space.workdirHint') }}</p>
          <div class="pick">
            <el-input
              v-model="workdir"
              class="mono-input"
              :placeholder="t('power.space.workdirPlaceholder')"
              :aria-label="t('power.space.workdirPath')"
              data-testid="workdir-path"
            />
            <el-button :loading="picking" data-testid="workdir-pick" @click="pick">{{ t('power.space.workdirPick') }}</el-button>
          </div>
          <el-alert v-if="workdirError" :title="workdirError" type="error" :closable="false" show-icon class="block" data-testid="workdir-error" />
          <template #footer>
            <el-button text @click="changing = false">{{ t('common.cancel') }}</el-button>
            <el-button
              type="primary"
              :loading="saving"
              :disabled="!workdir.trim() || workdir.trim() === (selected?.workdir ?? '')"
              data-testid="workdir-save"
              @click="saveWorkdir"
            >{{ t('power.space.workdirSave') }}</el-button>
          </template>
        </el-dialog>

        <!-- A familiar of a project that was put away since: it is said whose it is, and that project is a click away. -->
        <div v-if="archivedHome" class="archived-home nk-accent-card" role="note" data-testid="familiar-archived">
          <span class="archived-home__text">{{ t('power.space.archivedFamiliar', { project: archivedHome.name, year: archivedHome.archive_year }) }}</span>
          <el-button size="small" data-testid="familiar-archived-open" @click="choose(archivedHome)">
            {{ t('power.space.archivedOpen') }}
          </el-button>
        </div>

        <el-alert
          v-if="straysRead && strayUnresolved && !strayError"
          :title="t('power.space.strayNotFound')"
          type="info"
          :closable="false"
          show-icon
          class="block"
          data-testid="stray-not-found"
        />

        <el-tabs v-if="!strayUnresolved" v-model="tab" class="space-tabs">
          <el-tab-pane v-if="!isArchived && !selectedStray" :label="t('power.space.familiars.tab')" name="familiars" lazy>
            <FamiliarsPane
              :project="selected ? selected.name : null" :selected-id="familiarId" :settled="projectSettled"
              :start-view="typeof route.query.view === 'string' ? route.query.view : ''"
              @select="chooseFamiliar"
            />
          </el-tab-pane>
          <el-tab-pane v-if="!isArchived && !selectedStray" :label="t('power.space.tabs.activity')" name="activity" lazy>
            <ActivityPane :project="selected ? selected.name : null" />
          </el-tab-pane>
          <el-tab-pane v-if="!selectedStray" :label="t('power.space.tabs.rules')" name="rules">
            <RulesPane :scope="scope" :readonly="isArchived" />
          </el-tab-pane>
          <el-tab-pane :label="t('power.space.tabs.notes')" name="notes" lazy>
            <NotesPane :scope="scope" :readonly="isArchived" />
          </el-tab-pane>
          <el-tab-pane v-if="selected || selectedStray" :label="t('power.space.tabs.reviews')" name="reviews" lazy>
            <ReviewsPane :project="selected ? selected.name : (selectedStray?.scope ?? null)" :archive-year="selected?.archive_year || null" />
          </el-tab-pane>
          <el-tab-pane v-if="!selected && !selectedStray" :label="t('power.space.tabs.preferences')" name="preferences" lazy>
            <PreferencesPane />
          </el-tab-pane>
        </el-tabs>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConsoleEmbedded } from '@/components/layout/consoleNav'
import { useRoute, useRouter } from 'vue-router'
import { listProjects, listStrayTopics, pickDirectory, setProjectPRDelivery, setProjectWorkdir } from '@/api/console'
import type { ProjectPRDelivery as PRDelivery, SpaceProject, SpaceScope, SpaceStrayTopic } from '@/api/console'
import ActivityPane from '@/components/power/space/ActivityPane.vue'
import FamiliarsPane from '@/components/power/space/FamiliarsPane.vue'
import NotesPane from '@/components/power/space/NotesPane.vue'
import PreferencesPane from '@/components/power/space/PreferencesPane.vue'
import ProjectPRDelivery from '@/components/power/space/ProjectPRDelivery.vue'
import ReviewsPane from '@/components/power/space/ReviewsPane.vue'
import RulesPane from '@/components/power/space/RulesPane.vue'
import { describeConsoleError } from '@/components/power/powerFormat'

const { t, te } = useI18n()
// Under its entry's head in the console (a tab of it), the page's own heading is left out.
const embedded = useConsoleEmbedded()
const route = useRoute()
const router = useRouter()
const projects = ref<SpaceProject[]>([])
const strayTopics = ref<SpaceStrayTopic[]>([])
// Whether the projects were read, once at least: until then nothing is known of the one the address names.
const projectsRead = ref(false)
const straysRead = ref(false)
const loading = ref(false)
const error = ref('')
const strayError = ref('')
const changing = ref(false)
const workdir = ref('')
const workdirError = ref('')
const picking = ref(false)
const saving = ref(false)
const savingDeliveries = ref(new Set<string>())

const active = computed(() => projects.value.filter(project => !project.archive_year))
const archived = computed(() => projects.value.filter(project => project.archive_year))
// Which project is open is part of the address (`?project=`, and `?year=` for
// an archived one, named by its directory), so a link can point at it.
const selected = computed<SpaceProject | null>(() => {
  const name = typeof route.query.project === 'string' ? route.query.project : ''
  const year = typeof route.query.year === 'string' ? route.query.year : ''
  if (!name) return null
  return projects.value.find(project => (year
    ? project.archive_year === year && (project.directory || project.name) === name
    : !project.archive_year && project.name === name)) ?? null
})
const selectedStray = computed<SpaceStrayTopic | null>(() => {
  const raw = typeof route.query.project === 'string' ? route.query.project : ''
  const year = typeof route.query.year === 'string' ? route.query.year : ''
  if (!raw || year) return null
  const wanted = raw === '_daily' ? 'stray:_general' : raw
  return strayTopics.value.find(item => item.scope === wanted) ?? null
})
const strayUnresolved = computed(() => {
  const raw = typeof route.query.project === 'string' ? route.query.project : ''
  const year = typeof route.query.year === 'string' ? route.query.year : ''
  return (raw.startsWith('stray:') || (!year && raw === '_daily')) && !selectedStray.value
})
const isArchived = computed(() => !!selected.value?.archive_year)
// Whether it is known where the familiar the address names belongs. An address that names no
// project means the familiars of none. One that names a project: once the projects were read.
// It is that project's board then, or the project is not at work any more (put away, renamed)
// and none of its familiars is on any board: what was said in one of them is read all the same.
// Not while the projects are still read, nor when they could not be.
const projectSettled = computed(() => !(typeof route.query.project === 'string' && route.query.project) || projectsRead.value)
const scope = computed<SpaceScope>(() => {
  if (selectedStray.value) return { project: selectedStray.value.scope }
  const project = selected.value
  if (!project) return {}
  return project.archive_year
    ? { project: project.directory || project.name, archive_year: project.archive_year }
    : { project: project.name }
})
/**
 * The project, put away into the archive since, that the familiar the address names belongs to: the
 * address names it as it was named while it was at work (a link from a commission), and no project
 * at work has that name now. The latest of that name, where it was put away more than once.
 */
const archivedHome = computed<SpaceProject | null>(() => {
  const name = typeof route.query.project === 'string' ? route.query.project : ''
  if (!name || selected.value || selectedStray.value || !familiarId.value || !projectsRead.value || typeof route.query.year === 'string') return null
  const found = archived.value.filter(project => project.name === name)
  return found.sort((one, other) => (other.archived_at ?? 0) - (one.archived_at ?? 0))[0] ?? null
})
/** The familiar the address names (`?familiar=`, a session's id), shown up close among the familiars. */
const familiarId = computed(() => (typeof route.query.familiar === 'string' ? route.query.familiar : ''))
const tab = computed({
  get: () => {
    if (selectedStray.value) {
      const offered = ['notes', 'reviews']
      const wanted = String(route.query.tab || 'notes')
      return offered.includes(wanted) ? wanted : 'notes'
    }
    const offered = [...(isArchived.value ? [] : ['familiars', 'activity']), 'rules', 'notes', selected.value ? 'reviews' : 'preferences']
    // A link to a familiar opens on the familiars; one to a project or to everything on the rules.
    const wanted = String(route.query.tab || (familiarId.value ? 'familiars' : 'rules'))
    return offered.includes(wanted) ? wanted : 'rules'
  },
  // Left out of the address when it is the tab the address opens on by itself.
  set: (name: string) => {
    const fallback = selectedStray.value ? 'notes' : (familiarId.value ? 'familiars' : 'rules')
    void router.replace({
      query: { ...route.query, tab: name === fallback ? undefined : name },
    })
  },
})

function strayLabel(item: SpaceStrayTopic): string {
  return item.topic === '_general' ? t('power.space.strayGeneral') : item.topic
}

function chooseStray(item: SpaceStrayTopic) {
  void router.replace({ query: { project: item.scope } })
}

function chooseFamiliar(id: string) {
  // Chosen here, it opens at its work: the view the address asked for was for the one it named.
  void router.replace({ query: { ...route.query, tab: 'familiars', familiar: id, view: undefined } })
}

function isSelected(project: SpaceProject): boolean {
  const now = selected.value
  return !!now && now.name === project.name && now.archive_year === project.archive_year && now.directory === project.directory
}

function choose(project: SpaceProject | null) {
  void router.replace({ query: project
    ? { project: project.archive_year ? project.directory || project.name : project.name, year: project.archive_year || undefined }
    : {} })
}

async function load() {
  loading.value = true
  const loadProjects = async () => {
    try {
      const projRes = await listProjects()
      projects.value = projRes.projects
      projectsRead.value = true
      error.value = ''
    } catch (failure) {
      error.value = describeConsoleError(failure, t, te)
    }
  }
  const loadStrays = async () => {
    if (typeof listStrayTopics !== 'function') {
      strayTopics.value = []
      strayError.value = ''
      straysRead.value = true
      return
    }
    try {
      const strayRes = await listStrayTopics()
      strayTopics.value = Array.isArray(strayRes?.topics) ? strayRes.topics : []
      strayError.value = ''
      straysRead.value = true
    } catch (failure) {
      strayTopics.value = []
      strayError.value = describeConsoleError(failure, t, te)
      straysRead.value = false
    }
  }
  try {
    await Promise.all([loadProjects(), loadStrays()])
  } finally {
    loading.value = false
  }
}

function askWorkdir() {
  workdir.value = selected.value?.workdir ?? ''
  workdirError.value = ''
  changing.value = true
}

async function pick() {
  picking.value = true
  try {
    const chosen = await pickDirectory(workdir.value.trim() || selected.value?.workdir)
    if (chosen.path) workdir.value = chosen.path
    workdirError.value = ''
  } catch (failure) {
    workdirError.value = describeConsoleError(failure, t, te)
  } finally {
    picking.value = false
  }
}

async function saveWorkdir() {
  const project = selected.value
  if (!project) return
  saving.value = true
  try {
    const { project: changed } = await setProjectWorkdir(project.name, workdir.value.trim())
    const activeProject = projects.value.find(other => other.name === project.name && !other.archive_year)
    if (activeProject) activeProject.workdir = changed.workdir
    workdirError.value = ''
    changing.value = false
  } catch (failure) {
    workdirError.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}

async function saveDelivery(name: string, delivery: PRDelivery | null) {
  if (savingDeliveries.value.has(name)) return
  savingDeliveries.value.add(name)
  try {
    const { project } = await setProjectPRDelivery(name, delivery)
    const activeProject = projects.value.find(other => other.name === name && !other.archive_year)
    if (activeProject) activeProject.pr_delivery = project.pr_delivery
  } finally {
    savingDeliveries.value.delete(name)
  }
}

onMounted(() => void load())
</script>

<style scoped>
.familiar-space {
  width: 100%;
  max-width: 1240px;
  margin: 0 auto;
  box-sizing: border-box;
  padding: var(--nk-s-5) var(--nk-s-5) var(--nk-s-8) var(--nk-s-6);
}

.page-heading {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  padding: var(--nk-s-1) var(--nk-s-1) 0;
  margin-bottom: var(--nk-s-5);
}

.page-heading__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
}

.page-heading__sub {
  margin: 0;
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
  line-height: 1.6;
}

.layout {
  display: grid;
  grid-template-columns: 224px minmax(0, 1fr);
  gap: var(--nk-s-5);
  align-items: start;
}

/* ── Left scope navigation rail ── */
.scopes {
  min-width: 0;
  padding: var(--nk-s-3);
  min-height: 120px;
}

.scope-section--divided {
  margin-top: var(--nk-s-3);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.group {
  font: var(--nk-type-note);
  letter-spacing: calc(var(--nk-ls, 1) * .14em);
  color: var(--nk-ink-3);
  padding: 0 var(--nk-s-2) var(--nk-s-2);
}

.scope-items {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.scope {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  width: 100%;
  min-width: 0;
  border: 0;
  background: transparent;
  color: var(--nk-ink);
  font: inherit;
  text-align: left;
  padding: var(--nk-s-2) var(--nk-s-3);
  border-radius: var(--nk-r-row);
  cursor: pointer;
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease),
    box-shadow var(--nk-t-fast) var(--nk-ease);
}

.scope:hover {
  background: var(--nk-primary-soft);
}

.scope:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.scope.on {
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
  box-shadow: inset 3px 0 0 var(--nk-primary);
}

.scope .name {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.35;
  overflow-wrap: anywhere;
}

.scope small {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.35;
  overflow-wrap: anywhere;
}

.scope.on small {
  color: var(--nk-ink-2);
}

.body {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

/* ── Project summary card with .nk-kv rows ── */
.project {
  padding: var(--nk-s-5);
  margin-bottom: var(--nk-s-4);
}

.project__head {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
}

.project h2 {
  margin: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.project__desc {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

.space-kv {
  margin: var(--nk-s-4) 0 0;
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.space-kv__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-4);
}

.space-kv__key {
  min-width: 84px;
  flex: none;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.space-kv__val {
  flex: 1 1 180px;
  min-width: 0;
  margin: 0;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.space-kv__val--mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.space-kv__act {
  flex-shrink: 0;
  margin-inline-start: auto;
}

/* ── Tabs & dialog ── */
.space-tabs {
  min-width: 0;
}

.space-tabs :deep(.el-tabs__header) {
  margin: 0 0 var(--nk-s-4);
}

.space-tabs :deep(.el-tabs__content) {
  overflow: visible;
}

.space-tabs :deep(.el-tabs__item) {
  height: 40px;
  padding: 0 var(--nk-s-4);
  font-size: var(--nk-fs-sm);
}

.pick {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  margin: var(--nk-s-3) 0;
}

.pick .el-input {
  flex: 1 1 240px;
  min-width: 0;
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.muted {
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
  margin: 0;
}

.pad {
  padding: var(--nk-s-1) var(--nk-s-2) var(--nk-s-2);
}

.archived-home {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
  margin-bottom: var(--nk-s-4);
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-3) calc(var(--nk-s-4) + 3px);
  border-radius: var(--nk-r-ctl);
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

.archived-home__text {
  min-width: 0;
  flex: 1 1 220px;
}

.block {
  margin-bottom: var(--nk-s-3);
}

@media (max-width: 960px) {
  .layout {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--nk-s-3);
  }

  .scopes {
    min-height: 0;
    max-height: 184px;
    overflow-y: auto;
    scrollbar-width: thin;
    padding: var(--nk-s-2) var(--nk-s-3);
  }

  .scope-section {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--nk-s-1) var(--nk-s-2);
  }

  .scope-section--divided {
    margin-top: var(--nk-s-2);
    padding-top: var(--nk-s-2);
  }

  .group {
    padding: 0 var(--nk-s-1) 0 0;
    white-space: nowrap;
    flex: none;
  }

  .scope-items {
    display: flex;
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--nk-s-1);
    flex: 1 1 auto;
    min-width: 0;
  }

  .scope {
    flex-direction: row;
    align-items: baseline;
    gap: var(--nk-s-1);
    width: auto;
    max-width: 100%;
    padding: 4px var(--nk-s-2);
  }

  .scope[data-scope=""] small {
    display: none;
  }

  .scope .name {
    font-size: var(--nk-fs-xs);
  }

  .scope small {
    font-size: var(--nk-fs-xs);
    white-space: nowrap;
  }
}

@media (max-width: 768px) {
  .familiar-space {
    padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-6) var(--nk-s-5);
  }

  .page-heading {
    gap: var(--nk-s-1);
    margin-bottom: var(--nk-s-3);
  }

  .project {
    padding: var(--nk-s-3) var(--nk-s-4);
    margin-bottom: var(--nk-s-3);
  }

  .space-kv {
    margin-top: var(--nk-s-3);
    padding-top: var(--nk-s-2);
  }

  .space-tabs :deep(.el-tabs__header) {
    margin-bottom: var(--nk-s-3);
  }

  .space-tabs :deep(.el-tabs__item) {
    height: 36px;
    padding: 0 var(--nk-s-3);
  }
}

@media (prefers-reduced-motion: reduce) {
  .scope {
    transition: none;
  }
}
</style>
