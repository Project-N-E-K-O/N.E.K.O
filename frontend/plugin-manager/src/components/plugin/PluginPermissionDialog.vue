<template>
  <el-dialog
    class="perm-dialog-host"
    :model-value="true"
    :title="title"
    width="min(560px, 94vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="busy === null"
    :show-close="busy === null"
    append-to-body
    @close="close(false)"
  >
    <div class="perm-dialog perm-palette" :data-kind="request.kind" data-test="permission-dialog">
      <!-- ①, ③ and the inferred one: the items to decide, by tier -->
      <template v-if="request.kind !== 'firstUse'">
        <p class="perm-dialog__intro" data-test="dialog-intro">
          {{ t(introKey) }}
        </p>
        <p v-if="(request.kind === 'first' || request.kind === 'inferred') && current.grants_reset" class="perm-dialog__note" data-test="dialog-reset">
          {{
            current.grants_reset.at
              ? t('pluginConsent.tab.notices.grantsReset', { date: formatUseDate(current.grants_reset.at) })
              : t('pluginConsent.tab.notices.grantsResetPending')
          }}
        </p>
        <section v-for="section in sections" :key="section.tier" :data-tier="section.tier" class="perm-dialog__tier">
          <div class="perm-dialog__tier-head" :data-test="`dialog-tier-${section.tier}`">
            <span class="perm-dialog__dot" />{{ t(`pluginConsent.tab.tiers.${section.tier}`) }}
          </div>
          <div
            v-for="row in section.rows"
            :key="row.permission"
            class="perm-dialog__item"
            :class="{ 'perm-dialog__item--alert': row.reconcile === 'undeclared' }"
            :data-test="`dialog-item-${row.permission}`"
          >
            <div class="perm-dialog__item-head">
              <strong>{{ label(row.permission) }}</strong>
              <span v-if="row.declared?.level === 'require'" class="perm-dialog__tag" data-test="required">
                {{ t('pluginConsent.tab.level.require') }}
              </span>
              <span v-if="row.reconcile === 'undeclared'" class="perm-dialog__tag perm-dialog__tag--alert" data-test="undeclared">
                {{ t('pluginConsent.dialogs.undeclared') }}
              </span>
              <span class="perm-dialog__buttons">
                <el-button
                  size="small"
                  :type="row.state === 'granted' ? 'primary' : undefined"
                  :plain="row.state === 'granted'"
                  :disabled="busy !== null"
                  :loading="busy === row.permission"
                  :data-test="`dialog-allow-${row.permission}`"
                  @click="decide(row, 'granted')"
                >
                  {{ t('pluginConsent.tab.allow') }}
                </el-button>
                <el-button
                  size="small"
                  :type="row.state === 'denied' ? 'primary' : undefined"
                  :plain="row.state === 'denied'"
                  :disabled="busy !== null"
                  :data-test="`dialog-refuse-${row.permission}`"
                  @click="decide(row, 'denied')"
                >
                  {{ t('pluginConsent.tab.refuse') }}
                </el-button>
              </span>
            </div>
            <p class="perm-dialog__line">{{ itemLine(row) }}</p>
          </div>
        </section>
        <p v-if="request.kind === 'first' && later.length" class="perm-dialog__later" data-test="dialog-later">
          {{ t('pluginConsent.dialogs.first.later', { names: later.map((row) => label(row.permission)).join(t('pluginConsent.tab.listSeparator')) }) }}
        </p>
        <p v-if="request.kind === 'upgrade' && unchanged > 0" class="perm-dialog__muted" data-test="dialog-unchanged">
          {{ t('pluginConsent.dialogs.upgrade.unchanged', { n: unchanged }) }}
        </p>
      </template>

      <!-- ②: one permission used before it was decided -->
      <template v-else-if="usedRow">
        <div :data-tier="usedRow.tier" class="perm-dialog__tier">
          <div class="perm-dialog__tier-head" :data-test="`dialog-tier-${usedRow.tier}`">
            <span class="perm-dialog__dot" />{{ t(`pluginConsent.tab.tiers.${usedRow.tier}`) }}
          </div>
        </div>
        <p v-if="usedLine" class="perm-dialog__cause" data-test="dialog-cause">{{ usedLine }}</p>
        <p class="perm-dialog__line">{{ itemLine(usedRow) }}</p>
        <p v-if="partialBlock(catalog ?? null, usedRow.permission)" class="perm-dialog__partial" data-test="dialog-partial">
          {{ t('pluginConsent.tab.partialBlock') }}
        </p>
        <!-- A required item has no "when it may", as on the Permissions tab. -->
        <details v-if="usedRow.declared?.level !== 'require'" class="perm-dialog__when" data-test="dialog-when">
          <summary>{{ t('pluginConsent.dialogs.firstUse.when') }}</summary>
          <div class="perm-dialog__choices">
            <label v-for="choice in choices" :key="choice" class="perm-dialog__choice" :data-test="`dialog-when-${choice}`">
              <input
                v-model="condition"
                class="perm-dialog__radio"
                type="radio"
                name="perm-dialog-when"
                :value="choice"
                :disabled="busy !== null"
                @change="onChoiceChange"
              />
              <span class="nk-capbox">{{ t(`pluginConsent.tab.condition.${choice}`) }}</span>
            </label>
            <span class="perm-dialog__tag" data-test="self-reported">{{ t('pluginConsent.tab.condition.selfReported') }}</span>
          </div>
          <p v-if="lock" class="perm-dialog__muted" data-test="dialog-when-lock">
            {{ t(`pluginConsent.tab.condition.lock.${lock}`) }}
          </p>
        </details>
      </template>
      <p v-else class="perm-dialog__muted" data-test="dialog-gone">{{ t('pluginConsent.dialogs.firstUse.gone') }}</p>
    </div>

    <template #footer>
      <template v-if="request.kind === 'firstUse'">
        <template v-if="usedRow">
          <el-button
            :disabled="busy !== null"
            data-test="dialog-refuse"
            @click="decideUsed('denied')"
          >
            {{ t('pluginConsent.tab.refuse') }}
          </el-button>
          <el-button type="primary" :loading="busy !== null" data-test="dialog-allow" @click="decideUsed('granted')">
            {{ t('pluginConsent.tab.allow') }}
          </el-button>
        </template>
        <el-button v-else data-test="dialog-done" @click="close(false)">{{ t('pluginConsent.dialogs.done') }}</el-button>
      </template>
      <template v-else-if="start">
        <el-button text :disabled="busy !== null" data-test="dialog-skip" @click="close(false)">
          {{ t(request.kind === 'upgrade' ? 'pluginConsent.dialogs.upgrade.notStart' : 'pluginConsent.dialogs.first.notStart') }}
        </el-button>
        <el-button type="primary" :disabled="busy !== null" data-test="dialog-start" @click="close(true)">
          {{ remaining ? t('pluginConsent.dialogs.startUndecided', { n: remaining }) : t('pluginConsent.dialogs.start') }}
        </el-button>
      </template>
      <el-button v-else type="primary" :disabled="busy !== null" data-test="dialog-done" @click="close(false)">
        {{ remaining ? t('pluginConsent.dialogs.doneUndecided', { n: remaining }) : t('pluginConsent.dialogs.done') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { hasConsentWord, messageKeyReady } from '@/i18n'
import { ElMessage } from 'element-plus'
import { nkFlash } from '@/motion/nkFlash'
import '@/assets/styles/permissionPalette.css'
import {
  decidePermission,
  getPermissionPanel,
  type PanelRow,
  type PendingPermissions,
  type PermissionCatalog,
  type PermissionCondition,
  type PermissionPanel,
} from '@/api/pluginPermissions'
import { capabilityMessageKey } from '@/utils/pluginCapabilities'
import {
  conditionLock,
  decisionErrorKey,
  enforcementTag,
  firstUse,
  formatUseDate,
  formatUseTime,
  grantCondition,
  partialBlock,
  validPanel,
} from '@/utils/permissionTab'
import {
  conditionChoices,
  dialogSections,
  laterAsks,
  unchangedCount,
  undecidedCount,
  type DialogRequest,
} from '@/utils/permissionDialogs'

const props = defineProps<{
  panel: PermissionPanel
  pending: PendingPermissions | null
  request: DialogRequest
  pluginName: string
  /** The permission catalog, for "some ways of reading this cannot be blocked yet" (②). */
  catalog?: PermissionCatalog | null
  /** Shown before a start: the footer offers to start or not. Never blocks the start. */
  start?: boolean
  /** The UI language the panel was read in, when it was read before the dialog opened. */
  panelLocale?: string
}>()
const emit = defineEmits<{
  /** The dialog is done. ``start``: the user chose to start; ``changed``: a decision was saved. */
  result: [result: { start: boolean; changed: boolean }]
  /** Declared but never sent: keeps a lazy loader's close listener off the dialog. */
  close: []
}>()
const { t, locale } = useI18n()

const current = shallowRef<PermissionPanel>(props.panel)
const busy = ref<string | null>(null)
/** A decision was saved, or may have been: the tab reads the plugin again on close. */
let changed = false
/**
 * Rows answered here, as the server last returned them. A panel from the tab
 * may predate them, so it does not undo them; the server's own answers here
 * (a save, a read after a failed save) are newer and replace them.
 */
const answered = new Map<string, PanelRow>()

/** Moves when a panel from the tab shows another source: answers asked for before belong to the old one. */
let sourceGeneration = 0

/** A panel the server returned after the answers given here: it wins, and updates them. */
function showFresh(next: PermissionPanel) {
  for (const permission of [...answered.keys()]) {
    const row = next.rows.find((item) => item.permission === permission)
    if (row) answered.set(permission, row)
    else answered.delete(permission)
  }
  current.value = next
}
/** Decisions of an earlier source are cleared: answers given before do not apply. */
function sourceChanged(next: PermissionPanel, shown: PermissionPanel) {
  return (
    next.source.fingerprint8 !== shown.source.fingerprint8
    || next.source.channel !== shown.source.channel
    || JSON.stringify(next.grants_reset) !== JSON.stringify(shown.grants_reset)
  )
}
// The tab reads the panel again while a scan runs: newly found items show up here too.
watch(
  () => props.panel,
  (next) => {
    if (sourceChanged(next, current.value)) {
      answered.clear()
      sourceGeneration++
    }
    // A tab panel that already shows an answer given here is as new: its row is used.
    for (const row of next.rows) {
      const kept = answered.get(row.permission)
      if (kept && kept.state === row.state && kept.condition === row.condition) answered.delete(row.permission)
    }
    current.value = answered.size
      ? { ...next, rows: next.rows.map((row) => answered.get(row.permission) ?? row) }
      : next
    // A language read sent before this panel would show an older state over it: read again.
    if (reloadPending) void reloadForLocale()
  },
)

/** Moves with each language read here: an older one is dropped. */
let reloadSeq = 0
/** The UI language changed and the panel has not been read in it yet. */
let reloadPending = false
/** Declared reasons come in the UI language: read the panel again in the new one. */
async function reloadForLocale() {
  reloadPending = true
  // Any read still on its way is in an older language: dropped, even during a save.
  const seq = ++reloadSeq
  // Read once the save is done: an answer read now could predate it.
  if (busy.value !== null) return
  const generation = sourceGeneration
  try {
    const next = await getPermissionPanel(current.value.plugin_id)
    if (seq !== reloadSeq || generation !== sourceGeneration) return
    // A save began after this read: it could predate the save, so it is read again after it.
    if (busy.value !== null) return
    reloadPending = false
    if (validPanel(next)) showFresh(next)
  } catch {
    // Keep what is shown; still pending, so the next save or change reads it again.
  }
}
watch(locale, () => void reloadForLocale())
// The language may have changed after the panel handed in was read: read it in the current one.
if (props.panelLocale && props.panelLocale !== locale.value) void reloadForLocale()

const sections = computed(() => dialogSections(current.value, props.request))
const remaining = computed(() => undecidedCount(sections.value))
const later = computed(() => laterAsks(current.value))
const unchanged = computed(() =>
  props.request.kind === 'upgrade' ? unchangedCount(current.value, props.request.items) : 0,
)
const usedRow = computed(() =>
  props.request.kind === 'firstUse'
    ? current.value.rows.find((row) => row.permission === (props.request as { permission: string }).permission) ?? null
    : null,
)
const choices = computed(() => (usedRow.value ? conditionChoices(usedRow.value) : []))
const lock = computed(() => (usedRow.value ? conditionLock(usedRow.value, current.value.manifest) : null))
const condition = ref<PermissionCondition>('in_use')
// What the tab's "Allow" would save, so the folded "When it may" changes nothing by itself.
// A newer panel may take "any time" away from the same item: the choice is narrowed then.
watch(
  () => [usedRow.value?.permission, usedRow.value?.anytime_allowed] as const,
  ([permission], previous) => {
    const row = usedRow.value
    if (!row) return
    if (permission !== previous?.[0]) condition.value = grantCondition(row)
    else if (row.anytime_allowed === false) condition.value = 'in_use'
  },
  { immediate: true },
)

const introKey = computed(() => {
  switch (props.request.kind) {
    case 'first':
      return 'pluginConsent.dialogs.first.intro'
    case 'inferred':
      return 'pluginConsent.dialogs.inferred.intro'
    default:
      return 'pluginConsent.dialogs.upgrade.intro'
  }
})

const title = computed(() => {
  const name = props.pluginName
  switch (props.request.kind) {
    case 'first':
    case 'inferred':
      return props.start
        ? t('pluginConsent.dialogs.first.title', { name })
        : t('pluginConsent.dialogs.first.reviewTitle', { name })
    case 'upgrade':
      return t('pluginConsent.dialogs.upgrade.title', { name })
    default:
      return t('pluginConsent.dialogs.firstUse.title', {
        name,
        permission: label(props.request.permission),
      })
  }
})

const usedLine = computed(() => {
  const row = usedRow.value
  if (!row) return ''
  const uses = firstUse(props.pending, current.value.plugin_id, row)
  const use = props.pending?.first_use.find(
    (item) => item.plugin_id === current.value.plugin_id && item.permission === row.permission,
  )
  if (!uses || !use) return ''
  return [
    t(uses.atLeast ? 'pluginConsent.tab.firstUseAtLeast' : 'pluginConsent.tab.firstUse', { n: uses.count }),
    t('pluginConsent.tab.lastUse', { time: formatUseTime(use.at, t) }),
    t(row.last_used?.outcome === 'blocked' ? 'pluginConsent.tab.blocked' : 'pluginConsent.tab.wouldBlock'),
  ].join(' · ')
})

function label(permission: string) {
  const key = capabilityMessageKey(permission, 'title')
  return hasConsentWord(key) ? t(key) : permission
}
/** "The plugin says …", or for an item it did not declare, that it gives no reason. */
function itemLine(row: PanelRow) {
  const parts = [
    row.reconcile === 'undeclared' || !row.declared
      ? t('pluginConsent.tab.undeclaredWarning')
      : row.declared.reason
        ? t('pluginConsent.tab.pluginSays', { reason: row.declared.reason })
        : t('pluginConsent.tab.noReason'),
  ]
  const tag = enforcementTag(row)
  if (tag) parts.push(t(`pluginConsent.tab.${tag}`))
  else if (row.permission === 'system.env:read' || partialBlock(props.catalog ?? null, row.permission)) {
    parts.push(t('pluginConsent.tab.partialBlock'))
  }
  return parts.join(' · ')
}

async function save(row: PanelRow, state: 'granted' | 'denied', chosen?: PermissionCondition) {
  if (busy.value !== null) return false
  busy.value = row.permission
  // An answer for a source the tab has since replaced is not shown.
  const generation = sourceGeneration
  try {
    const keep = state === 'granted' ? grantCondition(row, chosen) : 'in_use'
    const next = await decidePermission(current.value.plugin_id, row.permission, state, keep)
    changed = true
    // Saved for a source since replaced: the dialog stays open for the new one.
    if (generation !== sourceGeneration) return false
    if (validPanel(next)) {
      answered.set(row.permission, row)
      showFresh(next)
    } else {
      // An answer of another shape: show the choice made, the tab reads it again.
      const shown = { ...row, state, condition: state === 'granted' ? keep : null }
      answered.set(row.permission, shown)
      current.value = {
        ...current.value,
        rows: current.value.rows.map((item) => (item.permission === row.permission ? shown : item)),
      }
    }
    return true
  } catch (error) {
    // Not awaited: the handler goes on; the toast waits for its on-demand words.
    void messageKeyReady(decisionErrorKey(error)).then((key) => ElMessage.error(t(key)))
    // The server may have stored it before the answer was lost: show what it holds.
    changed = true
    try {
      const held = await getPermissionPanel(current.value.plugin_id)
      if (validPanel(held) && generation === sourceGeneration) {
        answered.set(row.permission, row)
        showFresh(held)
      }
    } catch {
      // Keep what is shown; the tab reads the plugin again on close.
    }
    return false
  } finally {
    busy.value = null
    // A language read still on its way predates this save: read again, which drops it.
    if (reloadPending) void reloadForLocale()
  }
}
function decide(row: PanelRow, state: 'granted' | 'denied') {
  return save(row, state)
}
async function decideUsed(state: 'granted' | 'denied') {
  const row = usedRow.value
  if (!row) return
  // A required item is saved as the tab saves it (no condition of its own).
  const chosen = state === 'granted' && row.declared?.level !== 'require' ? condition.value : undefined
  if (await save(row, state, chosen)) close(false)
}
function onChoiceChange(event: Event) {
  if (event.isTrusted && event.currentTarget instanceof Element) {
    nkFlash(event.currentTarget)
  }
}
function close(startNow: boolean) {
  if (busy.value !== null) return
  emit('result', { start: startNow, changed })
}
</script>

<style scoped>
.perm-dialog {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  color: var(--nk-ink);
}
.perm-dialog__intro,
.perm-dialog__note {
  margin: 0;
  color: var(--nk-ink-2);
}
.perm-dialog__note {
  position: relative;
  overflow: hidden;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__note::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-warn);
  pointer-events: none;
}
.perm-dialog__tier {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.perm-dialog__tier-head {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--perm-tier-color);
}
.perm-dialog__item {
  position: relative;
  overflow: hidden;
  padding: 10px var(--nk-s-3);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
}
.perm-dialog__item::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--perm-tier-color);
  pointer-events: none;
}
.perm-dialog__item-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}
.perm-dialog__buttons {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.perm-dialog__buttons :deep(.el-button + .el-button) {
  margin-left: 0;
}
.perm-dialog__tag {
  padding: 0 6px;
  border-radius: var(--nk-r-mark);
  font-size: var(--nk-fs-xs);
  line-height: 20px;
  background: var(--perm-tier-tag, var(--nk-surface-sunken));
  color: var(--perm-tier-color, var(--nk-ink-2));
}
.perm-dialog__tag--alert {
  background: var(--nk-danger-soft);
  color: var(--nk-danger);
}
.perm-dialog__line {
  margin: var(--nk-s-1) 0 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__item--alert .perm-dialog__line {
  color: var(--nk-danger);
}
.perm-dialog__partial {
  margin: 0;
  color: var(--nk-danger);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__cause {
  position: relative;
  overflow: hidden;
  margin: 0;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__cause::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-primary);
  pointer-events: none;
}
.perm-dialog__later {
  margin: 0;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-line);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__muted {
  margin: 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-dialog__when summary {
  cursor: pointer;
  color: var(--nk-primary-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
}
.perm-dialog__choices {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3);
  margin-top: var(--nk-s-2);
}
.perm-dialog__choice {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  cursor: pointer;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
  transition: color var(--nk-t-base) var(--nk-ease);
}
.perm-dialog__choice:has(.perm-dialog__radio:checked) {
  color: var(--nk-ink);
  font-weight: 500;
}
.perm-dialog__radio {
  appearance: none;
  -webkit-appearance: none;
  position: relative;
  flex: none;
  width: 18px;
  height: 18px;
  margin: 0;
  border-radius: 50%;
  border: var(--nk-stroke) solid var(--nk-edge);
  background: var(--nk-surface-solid);
  cursor: pointer;
  transition:
    border-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease);
}
.perm-dialog__radio::after {
  content: "";
  position: absolute;
  inset: 0;
  margin: auto;
  width: 10px;
  height: 10px;
  background: var(--nk-on-lit);
  mask: var(--nk-star-mask) center / contain no-repeat;
  transform: scale(0);
  transition: transform var(--nk-t-fast) var(--nk-ease);
}
@media (forced-colors: active) {
  .perm-dialog__radio::after {
    background: CanvasText;
  }
}
.perm-dialog__radio:checked {
  background: var(--nk-lit) border-box;
  border-color: transparent;
  box-shadow: var(--nk-lit-glow);
}
.perm-dialog__radio:checked::after {
  transform: scale(1);
}
.perm-dialog__radio:not(:disabled):hover {
  border-color: var(--nk-primary);
  box-shadow: var(--nk-hover-ring), 0 0 0 4px var(--nk-primary-soft);
}
.perm-dialog__radio:checked:not(:disabled):hover {
  border-color: transparent;
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring), 0 0 0 4px var(--nk-primary-soft), var(--nk-lit-glow);
}
.perm-dialog__radio.is-just-lit {
  background: var(--nk-lit) border-box !important;
  filter: brightness(calc(1 + var(--nk-flare) * var(--nk-flare-gain))) !important;
  box-shadow: 0 0 0 calc((1 - var(--nk-flare)) * var(--nk-flare-ring)) color-mix(in srgb, var(--nk-lit-a) calc(var(--nk-flare) * var(--nk-flare-ring-a) * 100%), transparent), var(--nk-lit-glow) !important;
  animation: var(--nk-disc-fx, nk-bloom) var(--nk-t-fx) var(--nk-ease-fx) both !important;
}
.perm-dialog__radio.is-just-lit::after {
  animation: var(--nk-star-fx, nk-twinkle) var(--nk-t-glow) var(--nk-ease) both;
}
.perm-dialog__radio:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}
.perm-dialog__radio:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
@media (prefers-reduced-motion: reduce) {
  .perm-dialog__choice,
  .perm-dialog__radio,
  .perm-dialog__radio.is-just-lit,
  .perm-dialog__radio::after,
  .perm-dialog__radio.is-just-lit::after {
    transition: none !important;
    animation: none !important;
  }
}
</style>
