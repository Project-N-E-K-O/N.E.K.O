<template>
  <el-dialog v-model="renaming" :title="t('outside.rename.title')" width="440px" append-to-body>
    <el-input ref="field" v-model="title" maxlength="200" :aria-label="t('outside.rename.field')" data-testid="outside-title" @keydown.enter.prevent="save" />
    <p class="odlg__about">{{ t(there ? 'outside.rename.there' : 'outside.rename.here', { kind }) }}</p>
    <p v-if="wrong" class="odlg__wrong" role="status">{{ wrong }}</p>
    <template #footer>
      <el-button @click="renaming = false">{{ tt('common.cancel') }}</el-button>
      <el-button type="primary" :loading="busy" :disabled="!title.trim()" data-testid="outside-save" @click="save">{{ t('outside.rename.save') }}</el-button>
    </template>
  </el-dialog>
  <el-dialog v-model="removing" :title="t('outside.remove.title')" width="440px" append-to-body>
    <p class="odlg__title">{{ row?.title || t('outside.untitled') }}</p>
    <p class="odlg__about">{{ t(`outside.remove.${row?.missing ? 'gone' : can?.deletes || 'for_good'}`, { kind }) }}</p>
    <template v-if="!row?.missing">
      <p class="odlg__about">{{ t('outside.remove.open', { kind }) }}</p>
      <p v-if="!can?.tried" class="odlg__about">{{ t('outside.remove.untried', { kind }) }}</p>
    </template>
    <p v-if="wrong" class="odlg__wrong" role="status">{{ wrong }}</p>
    <template #footer>
      <!-- Not on Enter: it cannot be taken back. -->
      <el-button @click="removing = false">{{ t('outside.remove.no') }}</el-button>
      <el-button type="danger" plain :loading="busy" data-testid="outside-delete" @click="remove">{{ t('outside.remove.yes') }}</el-button>
    </template>
  </el-dialog>
  <!-- As it begins to close, it is not in front any more: what comes to its end while it fades out is told in the next. -->
  <el-dialog v-model="sharing" :title="t('outside.share.title')" width="460px" append-to-body @close="begin">
    <template v-if="!shared">
      <p class="odlg__about">{{ t(`outside.share.${sharer?.shared ? 'off' : 'on'}`, { kind: kindOf(sharer?.runtime ?? '').full }) }}</p>
      <p v-if="!sharer?.shared" class="odlg__about">{{ t('outside.share.cleaning') }}</p>
      <p v-if="wrong" class="odlg__wrong nk-selectable" role="status">{{ wrong }}</p>
    </template>
    <p v-else-if="shared.wrong" class="odlg__wrong nk-selectable" role="status">{{ shared.wrong }}</p>
    <template v-else>
      <p v-if="shared.elsewhere.length" class="odlg__about">{{ t('outside.share.elsewhere', { names: listed(shared.elsewhere) }) }}</p>
      <p v-else class="odlg__about nk-selectable">{{ shared.kept.length ? t('outside.share.kept', { where: shared.kept.join('\n') }) : t('outside.share.done') }}</p>
      <p v-if="shared.differing.length" class="odlg__about">{{ n('outside.share.differing', shared.differing.length) }}</p>
      <p v-if="shared.skipped.length" class="odlg__about">{{ t('outside.share.skipped', { names: listed(shared.skipped) }) }}</p>
    </template>
    <template #footer>
      <template v-if="!shared">
        <el-button @click="sharing = false">{{ tt('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy" data-testid="outside-share-yes" @click="doShare">{{ t(`outside.share.${sharer?.shared ? 'yesOff' : 'yesOn'}`) }}</el-button>
      </template>
      <el-button v-else type="primary" @click="sharing = false">{{ t('outside.share.close') }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { kindOf } from '../kinds'
import { useWords } from '../words'
import { shareOutside } from './client'
import type { Told } from './client'
import { refusalOf, useOutsideStore } from './store'
import type { OutsideKind, OutsideRow } from './types'

/** What is done with one of them that asks something first; and what is done at once. */
const { t, n, has } = useWords()
const { t: tt, locale } = useI18n()
const store = useOutsideStore()
const row = ref<OutsideRow | null>(null)
const renaming = ref(false)
const removing = ref(false)
const title = ref('')
const wrong = ref('')
const busy = ref(false)
const field = ref<{ focus: () => void; select: () => void } | null>(null)
const can = computed(() => (row.value ? store.can(row.value.runtime) : null))
const there = computed(() => Boolean(can.value?.renames && !row.value?.only_read && !row.value?.missing))
const kind = computed(() => kindOf(row.value?.runtime ?? '').full ?? '')

/** Why it did not work, in our words where there are some; and what the other program said, so that it can be told to somebody. */
function said(reason: unknown): string {
  const { code, detail } = refusalOf(reason)
  const why = [has(`outside.why.${code}`) ? t(`outside.why.${code}`) : t('outside.why.failed'), detail].filter(Boolean).join('：')
  return [why, ...leftBy(reason)].join('\n')
}
/** Some accounts had their own again for a while, before all were put back: where that is, and how much of it is not with the others'. */
function leftBy(reason: unknown): string[] {
  const { kept = [], partly = [], differing = [] } = (reason as { response?: { data?: { detail?: { kept?: string[]; partly?: string[]; differing?: string[] } } } }).response?.data?.detail ?? {}
  return [
    kept.length ? t('outside.share.left', { where: kept.join('\n') }) : '',
    partly.length ? t('outside.share.partly') : '',
    differing.length ? n('outside.share.differing', differing.length) : '',
  ].filter(Boolean)
}
/** Which dialog is in front: one that was closed as something was under way says nothing in the next. */
let front = 0
function begin() {
  front += 1
  busy.value = false
  wrong.value = ''
}
async function done(work: () => Promise<unknown>): Promise<{ why: string; still: boolean; left: boolean }> {
  const mine = front
  busy.value = true
  wrong.value = ''
  let why = ''
  let left = false
  try {
    await work()
  } catch (reason) {
    why = said(reason)
    left = leftBy(reason).length > 0
  }
  const still = mine === front
  if (still) {
    busy.value = false
    wrong.value = why
  }
  return { why, still, left }
}
async function save() {
  const name = title.value.trim()
  const of = row.value
  if (!of || !name || busy.value) return
  const { why, still } = await done(() => store.change(of.id, { title: name }))
  if (!why && still) renaming.value = false
}
async function remove() {
  const of = row.value
  if (!of || busy.value) return
  const { why, still } = await done(() => store.remove(of.id))
  if (!why && still) removing.value = false
}
async function act(what: string, of: OutsideRow) {
  begin()
  row.value = of
  if (what === 'rename') {
    title.value = of.title
    renaming.value = true
    await nextTick()
    field.value?.focus()
    field.value?.select()
  } else if (what === 'delete') removing.value = true
  else {
    const change = what === 'hide' || what === 'show' ? { hidden: what === 'hide' } : { archived: what === 'archive' }
    const { why } = await done(() => store.change(of.id, change))
    if (why) ElMessage.warning(why)
  }
}
// -- one set of sessions for several accounts --------------------------------------------------------------
const sharing = ref(false)
const sharer = ref<OutsideKind | null>(null)
const shared = ref<Told | null>(null)
const listed = (names: string[]) => new Intl.ListFormat(locale.value, { type: 'conjunction' }).format(names)
function share(runtime: string) {
  begin()
  sharer.value = store.can(runtime)
  shared.value = null
  sharing.value = Boolean(sharer.value)
}
async function doShare() {
  const of = sharer.value
  if (!of || busy.value) return
  const told: Told[] = []
  const { why, still, left } = await done(async () => { told.push(await shareOutside(of.runtime, !of.shared)) })
  if (still && sharing.value) shared.value = told[0] ?? null
  // Where a backup is, is not for a word that is gone in a moment.
  else if (left) store.untold.push({ kept: [], differing: [], skipped: [], elsewhere: [], wrong: why })
  else if (why) ElMessage.warning(why)
  // (That it went well needs no word of its own: the list shows it.)
  else store.untold.push(...told.filter((each) => each.kept.length || each.differing.length || each.skipped.length || each.elsewhere.length))
  void store.load()
}
watch(() => store.untold.length > 0 && !renaming.value && !removing.value && !sharing.value, (now) => {
  if (!now) return
  begin()
  shared.value = store.untold.shift()!
  sharing.value = true
  // Once the last one was drawn as closed: it hides itself, and one that is opened again before that would stay hidden.
}, { flush: 'post', immediate: true })
// Gone to another page meanwhile, the user is told when they are back.
onBeforeUnmount(begin)
defineExpose({ act, share })
</script>

<style scoped>
.odlg__title { margin: 0 0 8px; overflow-wrap: anywhere; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.odlg__about { margin: 8px 0 0; white-space: pre-line; overflow-wrap: anywhere; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); line-height: 1.7; }
.odlg__wrong { margin: 8px 0 0; white-space: pre-line; color: var(--nk-danger); font: var(--nk-type-hint); overflow-wrap: anywhere; }
</style>
