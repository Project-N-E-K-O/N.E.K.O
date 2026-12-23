<template>
  <ConsoleDrawer :model-value="modelValue" :title="t('kinds.partners.title')" :close-label="tt('common.close')" size="min(440px, calc(100vw - 48px))" testid="partners" @update:model-value="emit('update:modelValue', $event)">
    <template #sub>{{ t('kinds.partners.about', { name }) }}</template>
    <p class="mates__heed"><NekoIcon :icon="iconInfo" :size="16" /><span>{{ t('kinds.partners.outside') }}</span></p>
    <ul class="mates">
      <li v-for="each in rows" :key="each.name" :class="{ 'is-in': picked.has(each.name) }">
        <label class="mates__row">
          <el-checkbox :model-value="picked.has(each.name)" :disabled="!canCome(stateOf(each))" @update:model-value="toggle(each.name)" />
          <KindHead :kind="each.name" :state="stateOf(each)" />
          <span class="mates__text"><strong>{{ kindOf(each.name).full ?? t('kind.house') }}</strong><small>{{ canCome(stateOf(each)) ? t(`kinds.about.${aboutOf(each.name)}`) : t(`kinds.state.${stateOf(each)}`) }}</small></span>
        </label>
        <el-input v-if="picked.has(each.name)" v-model="notes[each.name]" class="mates__note" :placeholder="`${t('kinds.partners.note')}，${t('kinds.partners.noteHint')}`" maxlength="60" />
      </li>
    </ul>
    <p class="mates__from">{{ t('kinds.partners.from') }}</p>
  </ConsoleDrawer>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconInfo } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import KindHead from '../components/KindHead.vue'
import { kindOf } from '../kinds'
import { aboutOf } from '../summon/catalog'
import { canCome, isHere, stateOf } from '../summon/kindRow'
import type { KindRow } from '../summon/kindRow'
import { useWords } from '../words'

/** Which kinds one familiar may hand a part of its work to: only those the user ticked, and only from those that are here. */
defineProps<{ modelValue: boolean; name: string }>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean] }>()
const { t } = useWords()
const { t: tt } = useI18n()
const rows = ref<KindRow[]>([])
const picked = reactive(new Set<string>(['codex']))
const notes = reactive<Record<string, string>>({ codex: '审代码' })
const toggle = (kind: string) => { if (!picked.delete(kind)) picked.add(kind) }
void fetch('/console/runtimes').then((answer) => answer.json()).then((view) => { rows.value = view.runtimes.filter((each: KindRow) => isHere(stateOf(each))) })
</script>

<style scoped>
.mates { margin: 14px 0 0; padding: 0; list-style: none; }
.mates li { padding: 0 14px 0 4px; border-radius: var(--nk-r-ctl); }
.mates li.is-in { margin-block: 4px; padding-bottom: 14px; background: color-mix(in srgb, var(--nk-primary) 6%, transparent); }
.mates__row { display: grid; grid-template-columns: 24px 40px minmax(0, 1fr); align-items: center; column-gap: 16px; min-height: 66px; padding-inline-start: 10px; cursor: pointer; }
.mates__text { display: grid; row-gap: 3px; min-width: 0; }
.mates__text strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: calc(var(--nk-ls) * .04em); }
.mates__text small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.mates__note { margin-inline-start: 106px; width: calc(100% - 106px); }
.mates__heed { display: flex; align-items: center; gap: 10px; margin: 0; padding: 12px 16px; border-radius: var(--nk-r-ctl); background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.mates__from { margin: 18px 4px 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
