<template>
  <div v-if="meters.length" class="own" data-testid="own-quota">
    <GaugeRow
      v-for="meter in meters" :key="meter.of + meter.id" :label="windowWords(meter, words)" :value="t('kinds.low.left', { share: shareWords(leftIn(meter) / 100, locale) })"
      :beside="meter.resets_at ? ` · ${t('kinds.low.full', { when: backWords(meter.resets_at, words) })}` : ''" :share="meter.used_percent! / 100" :nearly="isNearly(meter)"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import GaugeRow from './GaugeRow.vue'
import { shareWords } from './numbers'
import type { OwnQuota } from './types'
import { backWords, isNearly, leftIn, metersOf, windowWords } from '../summon/accounts'
import { useWords } from '../words'

/** What is left of the user's account a familiar works with: a line for each thing it is counted by. */
const props = defineProps<{ own: OwnQuota }>()
const words = useWords()
const { t } = words
const { locale } = useI18n()
const meters = computed(() => metersOf(props.own))
</script>

<style scoped>
.own { display: grid; row-gap: 18px; }
</style>
