<template>
  <form class="what" @submit.prevent>
    <div class="nk-card what__say">
      <label class="what__label" for="what-about">{{ t('kinds.what.about') }}</label>
      <textarea id="what-about" v-model="form.about" class="what__about" rows="3" :placeholder="t('kinds.what.aboutHint')" data-testid="summon-about" />
      <button type="button" class="nk-btn nk-btn--secondary nk-btn--sm what__fill" :disabled="!form.about.trim() || !!busy" :aria-busy="busy === 'fill'" :title="tt('power.home.fillHint')" data-testid="summon-fill" @click="emit('fill')"><span>{{ t(busy === 'fill' ? 'kinds.what.filling' : 'kinds.what.fill') }}</span></button>
    </div>
    <label class="what__field"><span>{{ t('kinds.what.name') }}</span><el-input v-model="form.name" maxlength="80" :placeholder="t('kinds.what.nameHint')" data-testid="summon-name" /></label>
    <label class="what__field"><span>{{ t('kinds.what.folder') }}</span><el-input v-model="form.workdir" class="what__folder" :placeholder="t('kinds.what.folderHint')" data-testid="summon-folder"><template #suffix><button type="button" class="what__pick" :disabled="!!busy" :aria-label="t('kinds.what.choose')" :title="t('kinds.what.choose')" data-testid="summon-pick" @click.prevent="emit('pick')"><NekoIcon :icon="iconFolder" :size="17" /></button></template></el-input></label>
    <label class="what__field"><span>{{ t('kinds.what.duty') }}</span><el-input v-model="form.duty" maxlength="200" data-testid="summon-duty" /></label>
    <button type="button" class="what__more" :aria-expanded="more" data-testid="summon-more" @click="more = !more"><span>{{ t('kinds.what.more') }}</span><NekoIcon :icon="more ? iconChevUp : iconChevDown" :size="14" /></button>
    <FoldBox :open="more" class="what__fold">
      <div class="what__rest">
        <label class="what__field"><span>{{ tt('power.home.title') }}</span><el-input v-model="form.title" maxlength="60" :placeholder="tt('power.home.titlePlaceholder')" data-testid="summon-title" /></label>
        <div class="what__field">
          <span>{{ tt('power.home.preset') }}</span>
          <el-select v-model="form.preset" :aria-label="tt('power.home.preset')" data-testid="summon-preset"><el-option v-for="each in presets" :key="each.name" :value="each.name" :label="presetName(each)" /></el-select>
          <p v-if="form.preset === 'boss'">{{ tt('power.home.bossHint') }}</p>
        </div>
        <label class="what__field"><span>{{ tt('power.home.description') }}</span><el-input v-model="form.description" maxlength="300" data-testid="summon-description" /></label>
        <label class="what__field what__field--tall"><span>{{ tt('power.home.rules') }}</span><el-input v-model="form.rules" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" data-testid="summon-rules" /></label>
      </div>
    </FoldBox>
  </form>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown, iconChevUp, iconFolder } from 'virtual:neko-icons'
import type { FamiliarForm, FamiliarTemplate } from '@/api/console'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FoldBox from '../components/FoldBox.vue'
import { useWords } from '../words'

/** What it comes for. `busy`: what is being waited for just now. The rarer fields are folded away, in the console's words for them. */
defineProps<{ busy: 'fill' | 'pick' | 'make' | null; presets: Pick<FamiliarTemplate, 'name' | 'label'>[] }>()
const form = defineModel<FamiliarForm & { about: string; workdir: string }>({ required: true })
const emit = defineEmits<{ fill: []; pick: [] }>()
const { t } = useWords()
const { t: tt, te } = useI18n()
const more = ref(false)
const presetName = (each: Pick<FamiliarTemplate, 'name' | 'label'>) => (te(`power.home.presets.${each.name}`) ? tt(`power.home.presets.${each.name}`) : each.label || each.name)
</script>

<style scoped>
.what { display: grid; row-gap: 18px; }
.what__say { display: grid; padding: 18px 22px 16px; }
.what__label { color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.what__about { margin-top: 10px; padding: 0; border: 0; outline: none; resize: none; background: none; color: var(--nk-ink); font: var(--nk-fw-text) var(--nk-fs-md)/1.7 var(--nk-font); letter-spacing: calc(var(--nk-ls) * .03em); }
.what__about::placeholder { color: var(--nk-ink-3); }
.what__say:focus-within { box-shadow: 0 0 0 1px color-mix(in srgb, var(--nk-primary) 75%, transparent), 0 0 0 4px color-mix(in srgb, var(--nk-primary) 14%, transparent); }
.what__fill { justify-self: end; }
.what__field { display: grid; grid-template-columns: 148px minmax(0, 1fr); align-items: center; column-gap: 16px; padding-inline-start: 22px; color: var(--nk-ink-2); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.what__field--tall { align-items: start; }
.what__field--tall > span { padding-top: 6px; }
.what__field p { grid-column: 2; margin: 8px 0 0; font: var(--nk-type-note); line-height: 1.6; letter-spacing: var(--nk-type-note-track); }
.what__folder :deep(.el-input__wrapper) { padding-inline-end: 4px; }
.what__pick { display: grid; place-items: center; width: 26px; height: 26px; padding: 0; border: 0; border-radius: 50%; background: none; color: var(--nk-primary-ink); cursor: pointer; }
.what__pick:hover { background: var(--nk-primary-soft); }
.what__pick:disabled { opacity: .5; cursor: default; }
.what__pick:focus-visible { outline: 2px solid var(--nk-primary-ink); }
.what__more { display: inline-flex; align-items: center; gap: 6px; justify-self: start; height: 30px; padding: 0 22px; border: 0; background: none; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); cursor: pointer; }
/* What a field says before it is filled in, where it is too long for it. */
.what__field :deep(.el-input__inner) { text-overflow: ellipsis; }
/* Room for the ring around a field: what folds cuts off what stands out of it. */
.what__fold { margin-inline-end: -4px; }
.what__rest { display: grid; row-gap: 18px; padding: 4px 4px 8px 0; }
</style>
