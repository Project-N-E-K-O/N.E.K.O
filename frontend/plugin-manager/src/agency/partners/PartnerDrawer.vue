<template>
  <ConsoleDrawer :model-value="modelValue" :title="t('kinds.partners.title')" :close-label="tt('common.close')" size="min(440px, calc(100vw - 48px))" testid="partners" @update:model-value="emit('update:modelValue', $event)">
    <template #sub>{{ t('kinds.partners.about', { name }) }}</template>
    <p v-if="trouble" class="mates__trouble" role="alert">{{ trouble }}</p>
    <section v-for="group in groups" :key="group.id" class="mates" :data-group="group.id">
      <h3>{{ group.title }}</h3>
      <p v-if="group.id === 'outside'" class="mates__heed"><NekoIcon :icon="iconInfo" :size="16" /><span>{{ t('kinds.partners.outside') }}</span></p>
      <ul>
        <li v-for="each in group.rows" :key="each.name" :class="{ 'is-in': picked.has(each.name) }" :data-kind="each.name">
          <label class="mates__row">
            <el-checkbox :model-value="picked.has(each.name)" :disabled="!mayHave || (!canCome(stateOf(each)) && !picked.has(each.name))" @update:model-value="toggle(each.name)" />
            <KindHead :kind="each.name" :state="stateOf(each)" />
            <span class="mates__text"><strong>{{ kindOf(each.name).full ?? t('kind.house') }}</strong><small>{{ canCome(stateOf(each)) ? t(`kinds.about.${aboutOf(each.name)}`) : stateWords(stateOf(each), words) }}</small></span>
          </label>
          <label v-if="picked.has(each.name)" class="mates__note"><span>{{ t('kinds.partners.note') }}</span><el-input :model-value="picked.get(each.name)" :placeholder="t('kinds.partners.noteHint')" maxlength="120" @update:model-value="type(each.name, $event)" @change="change(each.name, 'note', $event)" /></label>
        </li>
      </ul>
    </section>
    <p v-if="groups.length && mayHave" class="mates__from">{{ t('kinds.partners.from') }}</p>
  </ConsoleDrawer>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconInfo } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import KindHead from '../components/KindHead.vue'
import { kindOf } from '../kinds'
import { aboutOf } from '../summon/catalog'
import { changePartners, listKinds, readPartners } from '../summon/client'
import type { PartnerChange, Partners } from '../summon/client'
import { canCome, isHere, isOurs, stateOf, stateWords } from '../summon/kindRow'
import type { KindRow } from '../summon/kindRow'
import { refusedWords } from '../summon/refused'
import { useWords } from '../words'
import { inTurn } from './inTurn'

/** Which kinds one familiar may hand a part of its work to: only those the user ticked, and only from those that are here. A tick counts at once. */
const props = defineProps<{ modelValue: boolean; session: string; name: string }>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean] }>()
const words = useWords()
const { t } = words
const { t: tt, te } = useI18n()
const rows = ref<KindRow[]>([])
/** What each that is ticked is there for, in the user's words. */
const picked = reactive(new Map<string, string>())
/** Those that need no tick. */
const always = ref<string[]>([])
const groups = computed(() => [
  { id: 'ours', title: t('kinds.partners.ours'), rows: rows.value.filter((row) => isOurs(row) && !always.value.includes(row.name)) },
  { id: 'outside', title: t('kinds.partners.outsideTitle'), rows: rows.value.filter((row) => !isOurs(row)) },
].filter((group) => group.rows.length))
const mayHave = ref(false)
const trouble = ref('')
const failed = (error: unknown) => { trouble.value = refusedWords(error, words, tt, te).said }
/** As the host keeps a note: what is a space to it is, which is not the same as `\s`. */
const tidy = (note: string) => note.replace(/[\p{White_Space}\u001c-\u001f]+/gu, ' ').replace(/^ | $/g, '')
/** The notes that are being written, each with what may have stood there as that was begun: no change yet, and not to be written over. */
const typed = new Map<string, string[]>()
function type(kind: string, note: string) {
  if (!typed.has(kind)) typed.set(kind, standing(kind, picked.get(kind) ?? ''))
  picked.set(kind, note)
}
/** As the host last had it. */
let last: Partners | null = null
function take(mates: Partners) {
  last = mates
  always.value = mates.always
  mayHave.value = mates.may_have
  if (!mates.may_have) trouble.value = t(`kinds.refused.${mates.why_not ?? 'partners_archived'}`)
  const being = [...typed.keys()].map((kind) => [kind, picked.get(kind)] as const)
  picked.clear()
  for (const each of mates.partners) picked.set(each.runtime, each.note)
  for (const [kind, note] of being) if (note !== undefined && picked.has(kind)) picked.set(kind, note)
}
/** What the user changed here and is not kept yet. */
const changes = new Map<string, PartnerChange>()
/** Those that went wrong, and nobody could say whether they were made all the same. */
let doubted: PartnerChange[] = []
/** Those of them that are on their way to the host. */
let sent = new Set<PartnerChange>()
/** How many there were, kept or not: a reading that was asked for before the last one says nothing of it. */
let made = 0
function change(kind: string, does: PartnerChange['does'], note = '') {
  // A note takes the place of the one the user had before them, and of no other that was written elsewhere since: not even of one that came here while they wrote.
  const over = typed.get(kind) ?? standing(kind, noteIn(last, kind))
  typed.delete(kind)
  if (does === 'remove') picked.delete(kind)
  else picked.set(kind, tidy(note))
  // One that is still to be added is added with what is said of it by then. One that is on its way is not added once more
  // by that: it may be taken away in another window in between.
  const waits = changes.get(kind)
  const still = waits && !sent.has(waits) ? waits : null
  const what = does === 'note' && still?.does === 'add' ? 'add' : does
  const was = what !== 'note' ? undefined : still?.does === 'note' ? still.was : over
  changes.set(kind, { runtime: kind, does: what, note: tidy(note), ...(was?.length && { was }) })
  // What went wrong is said until the user does something more, whatever else is kept meanwhile.
  trouble.value = ''
  made += 1
  keep()
}
/** What may stand there now: what is shown, or, where nobody could say whether one they wrote before was kept, either of the two. */
const standing = (kind: string, shown: string | undefined) => [...new Set([shown, ...doubted.filter((one) => one.runtime === kind && one.does === 'note').flatMap((one) => [one.note, ...(one.was ?? [])])])].filter((each) => each !== undefined)
const noteIn = (mates: Partners | null, kind: string) => mates?.partners.find((each) => each.runtime === kind)?.note
/** Nor is anything left to do where one is gone that only a note was written for. */
const isDone = ({ runtime, does, note }: PartnerChange, mates: Partners) => noteIn(mates, runtime) === (does === 'remove' ? undefined : note) || (does === 'note' && noteIn(mates, runtime) === undefined)
/** Another stands there than the one it was written in place of: that was written elsewhere, and stays. */
const isElsewhere = ({ runtime, does, note, was }: PartnerChange, mates: Partners) => does === 'note' && was !== undefined && ![undefined, note, ...was].includes(noteIn(mates, runtime))
const toggle = (kind: string) => change(kind, picked.has(kind) ? 'remove' : 'add')
/** Only what was changed here goes to the host, which changes that and nothing else. What could not be kept is taken back, so that no tick stands for nothing. */
function keep() {
  void inTurn(props.session, async () => {
    if (!changes.size) return
    const mine = new Map(changes)
    sent = new Set(mine.values())
    const asked = [...mine.values()]
    const forget = () => { for (const [kind, one] of mine) if (changes.get(kind) === one) changes.delete(kind) }
    try {
      const now = last = await changePartners(props.session, asked)
      forget()
      if (asked.some((one) => isElsewhere(one, now))) trouble.value = t('kinds.partners.noteElsewhere')
      // Made all the same, as is seen now, or something was said of it since that the host has: nothing went wrong after all.
      else if (doubted.length && doubted.every((one) => isDone(one, now) || (one.does !== 'remove' && mine.has(one.runtime) && noteIn(now, one.runtime) !== undefined))) trouble.value = ''
      doubted = []
    } catch (error) {
      forget()
      const now = await readPartners(props.session).catch(() => null)
      // It may be done, and only the answer was lost: then nothing went wrong.
      const undone = now && asked.filter((one) => !isDone(one, now))
      if (undone?.length && undone.every((one) => isElsewhere(one, now!))) trouble.value = t('kinds.partners.noteElsewhere')
      else if (!undone || undone.length) failed(error)
      doubted = now ? [] : [...doubted, ...asked]
      // What was said meanwhile of one that was not added is of nobody.
      if (now) for (const [kind, one] of mine) if (one.does === 'add' && changes.get(kind)?.does === 'note' && noteIn(now, kind) === undefined) changes.delete(kind)
      // One that was written over a note that may not have been kept takes the place of that, or of what that was to.
      for (const [kind, one] of mine) {
        const next = changes.get(kind)
        if (one.does !== 'note' || !one.was) continue
        if (next?.does === 'note' && next.was) changes.set(kind, { ...next, was: [...new Set([...next.was, ...one.was])] })
        // So does one that is still being written.
        const begun = typed.get(kind)
        if (begun) typed.set(kind, [...begun, ...one.was])
      }
      // Where not even that can be read: as it was when the host last said.
      last = now ?? last
    }
    if (last && !changes.size) take(last)
  })
}
let readings = 0
/** Each time it is opened: another kind may have come since, or the last try came to nothing. After what is still being kept, and never over a tick made meanwhile. */
async function read() {
  const mine = ++readings
  // Counted before it waits: a tick made meanwhile is newer than what is read then as well.
  const before = made
  await inTurn(props.session, async () => {})
  const stale = () => mine !== readings || before !== made
  try {
    const [kinds, mates] = await Promise.all([listKinds(), readPartners(props.session)])
    if (stale()) return
    trouble.value = ''
    doubted = []
    take(mates)
    // One that was ticked and has gone since stays in sight: it can only be unticked where it is seen.
    rows.value = kinds.runtimes.filter((each) => isHere(stateOf(each)) || picked.has(each.name))
  } catch (error) {
    if (!stale()) failed(error)
  }
}
watch(() => props.modelValue, (open) => { typed.clear(); if (open) void read() }, { immediate: true })
</script>

<style scoped>
.mates__trouble { margin: 0 4px 16px; color: var(--nk-danger); font: var(--nk-type-hint); line-height: 1.6; letter-spacing: var(--nk-type-hint-track); }
.mates + .mates { margin-top: 24px; }
.mates h3 { margin: 0 4px 6px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.mates ul { margin: 0; padding: 0; list-style: none; }
.mates li { padding: 0 14px 0 4px; border-radius: var(--nk-r-ctl); }
.mates li.is-in { margin-block: 4px; padding-bottom: 14px; background: color-mix(in srgb, var(--nk-primary) 6%, transparent); }
.mates__row { display: grid; grid-template-columns: 24px 40px minmax(0, 1fr); align-items: center; column-gap: 16px; min-height: 66px; padding-inline-start: 10px; cursor: pointer; }
.mates__text { display: grid; row-gap: 3px; min-width: 0; }
.mates__text strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: calc(var(--nk-ls) * .04em); }
.mates__text small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.mates__note { display: flex; align-items: center; gap: 12px; margin-inline-start: 106px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.mates__heed { display: flex; align-items: center; gap: 10px; margin: 0 0 6px; padding: 12px 16px; border-radius: var(--nk-r-ctl); background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.mates__note :deep(.el-input__inner) { text-overflow: ellipsis; }
.mates__from { margin: 22px 4px 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
