<template>
  <div class="unborn" :data-beside="item.id" data-testid="beside-ask">
    <div class="who">
      <span class="face" aria-hidden="true"><FamiliarAvatar :avatar="avatar" :profession="profession" look="unborn" :leader="item.leader" /></span>
      <span class="name">{{ item.leader ? t('power.home.presets.boss') : item.member || t('power.home.states.unborn') }}</span>
      <span class="state">{{ t('power.home.states.unborn') }}</span>
    </div>
    <AskBox :ask="item.ask" :busy="busy" :place="item.id" @answer="emit('answer', $event)" />
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="error" data-testid="beside-error" />
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed } from 'vue'
import AskBox from '../AskBox.vue'
import type { GivenAnswer } from '../ask'
import type { BesideAsk } from '../colony/useBesideAsks'
import FamiliarAvatar from '../colony/FamiliarAvatar.vue'
import { professionOf } from '../colony/figure/familiarIdentity'

/**
 * The familiar that would be opened for what waits for a busy one, or the leader a project
 * would get, drawn before it is there: what NekoPower asks of it, answered with a button.
 * Whoever shows it sends the answer.
 */
const props = defineProps<{ item: BesideAsk; profession?: string; busy: string; error: string }>()
const avatar = computed(() => props.item.leader ? 'boss' : props.item.ask.detail?.preset === 'shadow' ? 'shadow' : professionOf(String(props.item.ask.detail?.preset ?? '')) ?? 'general')
const emit = defineEmits<{ answer: [given: GivenAnswer] }>()
const { t } = useI18n()
</script>

<style scoped>
.unborn { padding: 10px 12px; border: 1px dashed var(--nk-warn); border-radius: var(--nk-r-ctl); background: var(--nk-card); }
.who { display: flex; align-items: center; gap: 8px; font-weight: 500; }
.face { display: block; flex: none; }
.name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.state { flex: none; font-size: var(--nk-fs-xs); font-weight: 500; color: var(--nk-warn); }
.error { margin-top: 8px; }
</style>
