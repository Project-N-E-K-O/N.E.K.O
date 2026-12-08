<template>
  <div class="familiar-space">
    <header class="page-heading">
      <h1>{{ t('power.space.title') }}</h1>
      <p>{{ t('power.space.subtitle') }}</p>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <el-alert v-if="strayError" :title="strayError" type="warning" :closable="false" show-icon class="block" data-testid="stray-error" />

    <div class="layout">
      <nav v-loading="loading" class="scopes" :aria-label="t('power.space.title')">
        <button class="scope" :class="{ on: !selected && !selectedStray && !strayUnresolved && !archivedHome }" data-scope="" @click="choose(null)">
          <span class="name">{{ t('power.space.global') }}</span>
          <small>{{ t('power.space.globalHint') }}</small>
        </button>
        <div class="group">{{ t('power.space.projects') }}</div>
        <p v-if="!loading && !active.length" class="muted pad">{{ t('power.space.noProjects') }}</p>
        <button
          v-for="project in active"
          :key="project.name"
          class="scope"
          :class="{ on: isSelected(project) }"
          :data-scope="project.name"
          @click="choose(project)"
        >
          <span class="name">{{ project.name }}</span>
          <small>{{ t('power.space.commissions', { count: project.commissions }) }}</small>
        </button>
        <template v-if="strayTopics.length">
          <div class="group">{{ t('power.space.strayTopics') }}</div>
          <button
            v-for="item in strayTopics"
            :key="item.scope"
            class="scope"
            :class="{ on: selectedStray?.scope === item.scope }"
            :data-scope="item.scope"
            @click="chooseStray(item)"
          >
            <span class="name">{{ strayLabel(item) }}</span>
            <small>{{ t('power.space.strayEntries', { count: item.entries }) }}</small>
          </button>
        </template>
        <template v-if="archived.length">
          <div class="group">{{ t('power.space.archived') }}</div>
          <button
            v-for="project in archived"
            :key="`${project.archive_year}/${project.directory || project.name}`"
            class="scope"
            :class="{ on: isSelected(project) }"
            :data-scope="`${project.archive_year}/${project.directory || project.name}`"
            @click="choose(project)"
          >
            <span class="name">{{ project.name }}</span>
            <small>{{ t('power.space.archivedIn', { year: project.archive_year }) }}</small>
          </button>
        </template>
      </nav>

      <div class="body">
        <section v-if="selected" class="project" data-testid="space-project">
          <h2>{{ selected.name }}</h2>
          <p v-if="selected.description" class="muted">{{ selected.description }}</p>
          <dl>
            <div>
              <dt>{{ t('power.space.workdir') }}</dt>
              <dd>{{ selected.workdir || t('power.space.workdirDefault') }}</dd>
              <el-button v-if="!isArchived" size="small" data-testid="workdir-change" @click="askWorkdir">
                {{ t('power.space.workdirChange') }}
              </el-button>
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
        <section v-else-if="selectedStray" class="project" data-testid="space-stray-topic">
          <h2>{{ strayLabel(selectedStray) }}</h2>
          <p v-if="selectedStray.summary" class="muted">{{ selectedStray.summary }}</p>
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
        <div v-if="archivedHome" class="archived-home" role="note" data-testid="familiar-archived">
          <span>{{ t('power.space.archivedFamiliar', { project: archivedHome.name, year: archivedHome.archive_year }) }}</span>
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

        <el-tabs v-if="!strayUnresolved" v-model="tab">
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
.familiar-space { max-width: 1280px; margin: 0 auto; padding: var(--nk-s-6); }
.page-heading { margin-bottom: 18px; }
h1 { margin: 0 0 8px; font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); }
.page-heading p { margin: 0; color: var(--nk-ink-2); line-height: 1.6; }
.layout { display: flex; gap: 18px; align-items: flex-start; }
.scopes { flex: none; width: 230px; background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 8px; min-height: 120px; }
.scope { display: flex; flex-direction: column; align-items: flex-start; width: 100%; border: 0; background: none; color: inherit; font: inherit; text-align: left; padding: 8px 10px; border-radius: var(--nk-r-row); cursor: pointer; }
.scope:hover { background: var(--nk-surface-2); }
.scope.on { background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.scope .name { font-weight: 500; overflow-wrap: anywhere; }
.scope small { color: var(--nk-ink-2); font-size: var(--nk-fs-xs); }
.group { font-size: var(--nk-fs-xs); color: var(--nk-ink-2); padding: 12px 10px 4px; }
.body { flex: 1; min-width: 0; }
.project { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 16px 20px; margin-bottom: 14px; }
.project h2 { margin: 0 0 6px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); overflow-wrap: anywhere; }
.project dl { margin: 10px 0 0; font-size: var(--nk-fs-sm); }
.project dl > div { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
.pick { display: flex; gap: 8px; margin: 12px 0; }
.project dt { color: var(--nk-ink-2); flex: none; }
.project dd { margin: 0; overflow-wrap: anywhere; }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; margin: 0; }
.pad { padding: 4px 10px 8px; }
.archived-home { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 12px; padding: 8px 12px; font-size: var(--nk-fs-sm); border-radius: var(--nk-r-ctl); background: var(--nk-card); border: 1px solid var(--nk-card-edge); }
.block { margin-bottom: 12px; }
@media (max-width: 860px) {
  .layout { flex-direction: column; }
  .scopes { width: 100%; }
}
</style>
