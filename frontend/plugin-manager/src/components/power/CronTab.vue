<template>
  <section v-loading="loading && !loaded" class="panel" data-testid="cron-tab">
    <div class="head">
      <div>
        <h2>{{ t('power.cron.title') }}</h2>
        <p class="muted">{{ t('power.cron.hint') }}</p>
      </div>
      <div class="head-actions">
        <el-button size="small" :loading="loading" data-testid="cron-refresh" @click="load">
          {{ t('power.cron.refresh') }}
        </el-button>
        <el-button size="small" type="primary" :disabled="busy !== ''" data-testid="cron-add" @click="openCreate">
          {{ t('power.cron.add') }}
        </el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="cron-error" />
    <p v-if="note" class="muted status-note" role="status" data-testid="cron-note">{{ note }}</p>

    <el-empty v-if="loaded && !jobs.length" :description="t('power.cron.empty')" data-testid="cron-empty" />

    <div v-else-if="jobs.length" class="rows-box">
      <table class="rows" data-testid="cron-table">
        <thead>
          <tr>
            <th>{{ t('power.cron.name') }}</th>
            <th>{{ t('power.cron.schedule') }}</th>
            <th>{{ t('power.cron.scope') }}</th>
            <th>{{ t('power.cron.nextRun') }}</th>
            <th>{{ t('power.cron.enabled') }}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.id" :data-cron-id="job.id">
            <td>
              <div class="title">{{ job.name }}</div>
              <div class="muted small prompt-preview">{{ job.prompt }}</div>
              <div class="tags">
                <el-tag size="small" effect="plain">
                  {{ job.recurring ? t('power.cron.recurring') : t('power.cron.oneShot') }}
                </el-tag>
                <el-tag size="small" effect="plain" type="info">
                  {{ deliveryLabel(job.delivery) }}
                </el-tag>
                <el-tag v-if="job.last_status" size="small" effect="plain" :type="lastStatusType(job.last_status)">
                  {{ job.last_status }}
                </el-tag>
              </div>
            </td>
            <td class="mono" :data-label="t('power.cron.schedule')">{{ job.schedule }}</td>
            <td class="muted" :data-label="t('power.cron.scope')">{{ job.project || t('power.home.loose') }}</td>
            <td class="muted small" :data-label="t('power.cron.nextRun')">
              <div>{{ formatTime(job.next_run_at) }}</div>
              <div v-if="job.last_run_at">{{ t('power.cron.lastRun', { time: formatTime(job.last_run_at) }) }}</div>
            </td>
            <td class="toggle">
              <el-switch
                :model-value="job.enabled"
                :loading="busy === `toggle:${job.id}`"
                :disabled="busy !== ''"
                :aria-label="job.name"
                :data-cron-toggle="job.id"
                @change="(val: string | number | boolean) => toggleEnabled(job, val === true)"
              />
            </td>
            <td class="act">
              <el-button
                size="small"
                :loading="busy === `run:${job.id}`"
                :disabled="busy !== ''"
                :data-cron-run="job.id"
                @click="runNow(job)"
              >
                {{ t('power.cron.runNow') }}
              </el-button>
              <el-button size="small" :disabled="busy !== ''" :data-cron-edit="job.id" @click="openEdit(job)">
                {{ t('power.cron.edit') }}
              </el-button>
              <el-button size="small" type="danger" plain :disabled="busy !== ''" :data-cron-delete="job.id" @click="askDelete(job)">
                {{ t('power.cron.delete') }}
              </el-button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <el-dialog
      v-model="editing"
      :title="t(form.id ? 'power.cron.editTitle' : 'power.cron.createTitle')"
      width="560px"
      :close-on-click-modal="busy !== 'save'"
      :close-on-press-escape="busy !== 'save'"
      :show-close="busy !== 'save'"
    >
      <el-form label-position="top" :disabled="busy === 'save'" @submit.prevent>
        <el-form-item :label="t('power.cron.name')">
          <el-input v-model="form.name" maxlength="120" data-testid="cron-form-name" />
        </el-form-item>

        <el-form-item :label="t('power.cron.mode')">
          <el-radio-group v-model="form.recurring" data-testid="cron-form-recurring">
            <el-radio :value="true">{{ t('power.cron.recurring') }}</el-radio>
            <el-radio :value="false">{{ t('power.cron.oneShot') }}</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item :label="t('power.cron.schedule')">
          <div v-if="form.recurring" class="presets">
            <button
              v-for="preset in SCHEDULE_PRESETS"
              :key="preset.expr"
              type="button"
              class="preset-chip"
              :class="{ active: form.schedule.trim() === preset.expr }"
              :disabled="busy === 'save'"
              @click="form.schedule = preset.expr"
            >
              {{ t(`power.cron.presets.${preset.key}`) }}
            </button>
          </div>
          <el-input
            v-model="form.schedule"
            :placeholder="form.recurring ? '0 9 * * 1-5' : '2026-12-01T09:00:00'"
            data-testid="cron-form-schedule"
          />
          <p class="muted small hint-line">
            {{ form.recurring ? t('power.cron.cronHint') : t('power.cron.oneShotHint') }}
          </p>
        </el-form-item>

        <el-form-item :label="t('power.cron.prompt')">
          <el-input
            v-model="form.prompt"
            type="textarea"
            :autosize="{ minRows: 3, maxRows: 8 }"
            data-testid="cron-form-prompt"
          />
        </el-form-item>

        <div class="form-row">
          <el-form-item :label="t('power.cron.scope')" class="half">
            <el-select v-model="form.project" clearable :placeholder="t('power.home.loose')" data-testid="cron-form-project">
              <el-option value="" :label="t('power.home.loose')" />
              <el-option v-for="proj in projects" :key="proj" :value="proj" :label="proj" />
            </el-select>
          </el-form-item>
          <el-form-item :label="t('power.cron.delivery')" class="half">
            <el-select v-model="form.delivery" data-testid="cron-form-delivery">
              <el-option value="passive" :label="t('power.cron.deliveries.passive')" />
              <el-option value="proactive" :label="t('power.cron.deliveries.proactive')" />
              <el-option value="silent" :label="t('power.cron.deliveries.silent')" />
            </el-select>
          </el-form-item>
        </div>

        <div class="flags">
          <el-checkbox v-model="form.catch_up">{{ t('power.cron.catchUp') }}</el-checkbox>
          <el-checkbox v-if="form.recurring" v-model="form.no_expiry">{{ t('power.cron.noExpiry') }}</el-checkbox>
        </div>
      </el-form>
      <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon data-testid="cron-form-error" />
      <template #footer>
        <el-button text :disabled="busy === 'save'" @click="editing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy === 'save'" data-testid="cron-form-save" @click="save">
          {{ t('power.cron.save') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="deleting" :title="t('power.cron.deleteTitle')" width="420px">
      <p>{{ target?.name }}</p>
      <p class="muted">{{ t('power.cron.deleteText') }}</p>
      <template #footer>
        <el-button text @click="deleting = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="busy === 'delete'" data-testid="cron-delete-confirm" @click="confirmDelete">
          {{ t('power.cron.delete') }}
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { createCronJob, deleteCronJob, listCronJobs, listProjects, runCronJobNow, updateCronJob } from '@/api/console'
import type { CronDelivery, CronJob } from '@/api/console'
import { describeConsoleError } from './powerFormat'

const SCHEDULE_PRESETS = [
  { key: 'dailyNine', expr: '0 9 * * *' },
  { key: 'weekdaysNine', expr: '0 9 * * 1-5' },
  { key: 'hourly', expr: '0 * * * *' },
  { key: 'weeklyMon', expr: '0 9 * * 1' },
] as const

const { t, te, locale } = useI18n()
const jobs = ref<CronJob[]>([])
const projects = ref<string[]>([])
const loaded = ref(false)
const loading = ref(false)
const busy = ref('')
const error = ref('')
const note = ref('')
const editing = ref(false)
const deleting = ref(false)
const formError = ref('')
const target = ref<CronJob | null>(null)
const form = reactive({
  id: '',
  name: '',
  schedule: '0 9 * * 1-5',
  prompt: '',
  recurring: true,
  project: '',
  delivery: 'passive' as CronDelivery,
  catch_up: true,
  no_expiry: false,
})

function deliveryLabel(delivery: string): string {
  const key = `power.cron.deliveries.${delivery}`
  return te(key) ? t(key) : delivery
}

function lastStatusType(status: string): 'success' | 'danger' | 'warning' | 'info' {
  if (status === 'dispatched' || status === 'done') return 'success'
  if (status === 'failed' || status === 'error') return 'danger'
  if (status === 'skipped' || status === 'missed') return 'warning'
  return 'info'
}

function formatTime(epoch: number | null | undefined): string {
  if (!epoch) return '—'
  try {
    return new Date(epoch * 1000).toLocaleString(locale.value)
  } catch {
    return new Date(epoch * 1000).toISOString()
  }
}

let loadGeneration = 0

async function load() {
  const gen = ++loadGeneration
  loading.value = true
  try {
    const [jobRes, projRes] = await Promise.all([
      listCronJobs(),
      listProjects().catch(() => ({ projects: [] })),
    ])
    if (gen !== loadGeneration) return
    jobs.value = jobRes.jobs ?? []
    projects.value = (projRes.projects ?? [])
      .filter(p => p.status !== 'archived')
      .map(p => p.name)
    error.value = ''
  } catch (failure) {
    if (gen !== loadGeneration) return
    error.value = describeConsoleError(failure, t, te)
  } finally {
    if (gen === loadGeneration) {
      loaded.value = true
      loading.value = false
    }
  }
}

let formGeneration = 0
let editOrigin = { schedule: '', recurring: true, no_expiry: false }

function openCreate() {
  formGeneration += 1
  editOrigin = { schedule: '', recurring: true, no_expiry: false }
  Object.assign(form, {
    id: '',
    name: '',
    schedule: '0 9 * * 1-5',
    prompt: '',
    recurring: true,
    project: '',
    delivery: 'passive' as CronDelivery,
    catch_up: true,
    no_expiry: false,
  })
  formError.value = ''
  editing.value = true
}

function openEdit(job: CronJob) {
  formGeneration += 1
  const noExpiry = job.recurring && job.expires_at === null
  editOrigin = { schedule: job.schedule, recurring: job.recurring, no_expiry: noExpiry }
  Object.assign(form, {
    id: job.id,
    name: job.name,
    schedule: job.schedule,
    prompt: job.prompt,
    recurring: job.recurring,
    project: job.project ?? '',
    delivery: (job.delivery as CronDelivery) || 'passive',
    catch_up: job.catch_up,
    no_expiry: noExpiry,
  })
  formError.value = ''
  editing.value = true
}

async function save() {
  if (!form.name.trim() || !form.schedule.trim() || !form.prompt.trim()) {
    formError.value = t('power.cron.required')
    return
  }
  const gen = formGeneration
  busy.value = 'save'
  formError.value = ''
  try {
    if (form.id) {
      const trimmedSchedule = form.schedule.trim()
      const scheduleChanged = trimmedSchedule !== editOrigin.schedule
      const recurringChanged = form.recurring !== editOrigin.recurring
      // Omit unchanged scheduling fields so editing metadata (name/prompt) never cancels a claimed or queued run.
      const updatePayload: Parameters<typeof updateCronJob>[1] = {
        name: form.name.trim(),
        prompt: form.prompt.trim(),
        project: form.project || null,
        delivery: form.delivery,
        catch_up: form.catch_up,
      }
      if (scheduleChanged) updatePayload.schedule = trimmedSchedule
      if (recurringChanged) updatePayload.recurring = form.recurring
      if (form.recurring && (recurringChanged || form.no_expiry !== editOrigin.no_expiry)) {
        updatePayload.no_expiry = form.no_expiry
      } else if (!form.recurring && editOrigin.recurring) {
        updatePayload.expires_at = null
      }
      await updateCronJob(form.id, updatePayload)
    } else {
      await createCronJob({
        name: form.name.trim(),
        schedule: form.schedule.trim(),
        prompt: form.prompt.trim(),
        recurring: form.recurring,
        project: form.project || null,
        delivery: form.delivery,
        catch_up: form.catch_up,
        no_expiry: form.no_expiry,
      })
    }
    if (formGeneration === gen) editing.value = false
    note.value = t('power.cron.saved')
    await load()
  } catch (failure) {
    if (formGeneration === gen) formError.value = describeConsoleError(failure, t, te)
  } finally {
    busy.value = ''
  }
}

async function toggleEnabled(job: CronJob, enabled: boolean) {
  busy.value = `toggle:${job.id}`
  note.value = ''
  try {
    await updateCronJob(job.id, { enabled })
    await load()
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    busy.value = ''
  }
}

async function runNow(job: CronJob) {
  busy.value = `run:${job.id}`
  note.value = ''
  try {
    const res = await runCronJobNow(job.id)
    const said = res?.status === 'skipped' ? 'skipped' : res?.status === 'low_disk' ? 'lowDisk' : 'triggered'
    note.value = t(`power.cron.${said}`, { name: job.name })
    await load()
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    busy.value = ''
  }
}

function askDelete(job: CronJob) {
  target.value = job
  deleting.value = true
}

async function confirmDelete() {
  if (!target.value) return
  busy.value = 'delete'
  note.value = ''
  try {
    await deleteCronJob(target.value.id)
    deleting.value = false
    target.value = null
    note.value = t('power.cron.deleted')
    await load()
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    busy.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.panel { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
.head h2 { margin: 0 0 4px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.head-actions { display: flex; gap: 8px; flex-shrink: 0; }
.head-actions .el-button + .el-button { margin-left: 0; }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; margin: 0; }
.small { font-size: var(--nk-fs-xs); }
.block { margin-bottom: 12px; }
.status-note { margin-bottom: 10px; color: var(--nk-primary-ink); }
/* Its own box, not the panel: what is measured here would also hold the dialog's overlay in. */
.rows-box { container: cron / inline-size; }
.rows { width: 100%; border-collapse: collapse; margin-top: 8px; }
.rows th, .rows td { text-align: left; padding: 10px 8px; border-top: 1px solid var(--nk-card-edge); vertical-align: top; }
.rows th { border-top: 0; font-weight: 500; font-size: var(--nk-fs-sm); color: var(--nk-ink-2); }
.title { font-weight: 500; overflow-wrap: anywhere; }
.prompt-preview { max-width: 340px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.tags { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
.mono { font-family: var(--nk-font-mono); letter-spacing: 0; font-size: var(--nk-fs-xs); white-space: nowrap; }
.act { text-align: right; white-space: nowrap; }

/* A narrow panel has no room for six columns, and the three buttons were out of it altogether: each
   job stands on its own there, what it is called with its switch, the rest below it under its name. */
@container cron (max-width: 760px) {
  .rows, .rows tbody { display: block; }
  .rows thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .rows tbody tr { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)) auto; gap: 6px 16px; padding: 12px 0; border-top: 1px solid var(--nk-card-edge); }
  .rows td { display: block; padding: 0; border-top: 0; }
  .rows td:first-child { grid-column: 1 / 3; grid-row: 1; }
  .rows .toggle { grid-column: 3; grid-row: 1; }
  /* A one-shot job says its time in full (2026-12-20T09:00:00+00:00): wider than its column here. */
  .rows .mono { white-space: normal; overflow-wrap: anywhere; }
  .rows td[data-label]::before { content: attr(data-label); display: block; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
  .rows td[data-label]:nth-child(4) { grid-column: 1 / -1; }
  .rows .act { grid-column: 1 / -1; text-align: start; white-space: normal; }
}
.act .el-button + .el-button { margin-left: 6px; }
.presets { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.preset-chip { font: inherit; font-size: var(--nk-fs-xs); padding: 3px 10px; border-radius: var(--nk-r-pill); border: 1px solid var(--nk-edge); background: var(--nk-surface-2); color: var(--nk-ink-2); cursor: pointer; }
.preset-chip.active { border-color: var(--nk-primary); color: var(--nk-primary-ink); background: var(--nk-primary-soft); }
.hint-line { margin-top: 4px; }
.form-row { display: flex; gap: 12px; }
.half { flex: 1; }
.flags { display: flex; flex-wrap: wrap; gap: 16px; margin-bottom: 8px; }
</style>
