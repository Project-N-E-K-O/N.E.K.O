<template>
  <form class="what" @submit.prevent>
    <div class="nk-card what__say">
      <label class="what__label" for="what-about">{{ t('kinds.what.about') }}</label>
      <textarea id="what-about" v-model="form.about" class="what__about" rows="3" :placeholder="t('kinds.what.aboutHint')" data-testid="summon-about" />
      <button type="button" class="nk-btn nk-btn--secondary nk-btn--sm what__fill" :disabled="!form.about.trim()" data-testid="summon-fill" @click="emit('fill')"><span>{{ t('kinds.what.fill') }}</span></button>
    </div>
    <label class="what__field"><span>{{ t('kinds.what.name') }}</span><el-input v-model="form.name" maxlength="80" :placeholder="t('kinds.what.nameHint')" data-testid="summon-name" /></label>
    <label class="what__field"><span>{{ t('kinds.what.folder') }}</span><el-input v-model="form.workdir" class="what__folder" :placeholder="t('kinds.what.folderHint')" data-testid="summon-folder"><template #suffix><button type="button" class="what__pick" :aria-label="t('kinds.what.choose')" :title="t('kinds.what.choose')" @click.prevent="emit('pick')"><NekoIcon :icon="iconFolder" :size="17" /></button></template></el-input></label>
    <label class="what__field"><span>{{ t('kinds.what.duty') }}</span><el-input v-model="form.duty" maxlength="200" data-testid="summon-duty" /></label>
    <button type="button" class="what__more"><span>{{ t('kinds.what.more') }}</span><NekoIcon :icon="iconChevDown" :size="14" /></button>
  </form>
</template>

<script setup lang="ts">
import { iconChevDown, iconFolder } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'

const form = defineModel<{ about: string; name: string; workdir: string; duty: string }>({ required: true })
const emit = defineEmits<{ fill: []; pick: [] }>()
const { t } = useWords()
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
.what__folder :deep(.el-input__wrapper) { padding-inline-end: 4px; }
.what__pick { display: grid; place-items: center; width: 26px; height: 26px; padding: 0; border: 0; border-radius: 50%; background: none; color: var(--nk-primary-ink); cursor: pointer; }
.what__pick:hover { background: var(--nk-primary-soft); }
.what__pick:focus-visible { outline: 2px solid var(--nk-primary-ink); }
.what__more { display: inline-flex; align-items: center; gap: 6px; justify-self: start; height: 30px; padding: 0 22px; border: 0; background: none; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); cursor: pointer; }
</style>
