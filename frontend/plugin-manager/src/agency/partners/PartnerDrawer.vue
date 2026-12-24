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
          <label v-if="picked.has(each.name)" class="mates__note"><span>{{ t('kinds.partners.note') }}</span><el-input :model-value="picked.get(each.name)" :placeholder="t('kinds.partners.noteHint')" maxlength="120" @update:model-value="type(each.name, $event)" @change="change(each.name, $event)" /></label>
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
import { listKinds, readPartners, writePartners } from '../summon/client'
import type { Partners } from '../summon/client'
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
/** The notes that are being written: no change yet, and not to be written over. */
const typed = new Set<string>()
function type(kind: string, note: string) {
  typed.add(kind)
  picked.set(kind, note)
}
function take(mates: Partners) {
  always.value = mates.always
  mayHave.value = mates.may_have
  if (!mates.may_have) trouble.value = t(`kinds.refused.${mates.why_not ?? 'partners_archived'}`)
  const being = [...typed].map((kind) => [kind, picked.get(kind)] as const)
  picked.clear()
  for (const each of mates.partners) picked.set(each.runtime, each.note)
  for (const [kind, note] of being) if (note !== undefined && picked.has(kind)) picked.set(kind, note)
}
/** What the user changed here and is not kept yet: its note, or null where the tick was taken away. */
const changes = new Map<string, string | null>()
/** How many there were, kept or not: a reading that was asked for before the last one says nothing of it. */
let made = 0
function change(kind: string, to: string | null) {
  typed.delete(kind)
  if (to === null) picked.delete(kind)
  else picked.set(kind, to)
  changes.set(kind, to)
  made += 1
  keep()
}
const toggle = (kind: string) => change(kind, picked.has(kind) ? null : '')
/**
 * The host takes the whole list each time. So it is read first, and only what was changed here is changed in it: another
 * window may have taken a tick away since, and that is not to be undone by a list from before. What could not be kept
 * is taken back, so that no tick stands for nothing.
 */
function keep() {
  void inTurn(props.session, async () => {
    if (!changes.size) return
    const mine = new Map(changes)
    try {
      // One of a kind there is no more cannot be seen here, and with it the host would take none of them.
      const list = new Map((await readPartners(props.session)).partners.filter((each) => each.code !== 'runtime_unknown').map((each) => [each.runtime, each.note]))
      for (const [kind, to] of mine) if (to === null) list.delete(kind); else list.set(kind, to.trim())
      await writePartners(props.session, [...list].map(([runtime, note]) => ({ runtime, note })))
      for (const [kind, to] of mine) if (changes.get(kind) === to) changes.delete(kind)
      // What became of the others elsewhere; a note that is being typed stays as it is.
      for (const kind of [...picked.keys()]) if (!list.has(kind) && !changes.has(kind)) picked.delete(kind)
      for (const [kind, note] of list) if (!picked.has(kind) && !changes.has(kind)) picked.set(kind, note)
      trouble.value = ''
    } catch (error) {
      for (const [kind, to] of mine) if (changes.get(kind) === to) changes.delete(kind)
      failed(error)
      await readPartners(props.session).then((mates) => { if (!changes.size) take(mates) }, () => {})
    }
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
