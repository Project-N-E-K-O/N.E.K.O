<template>
  <KindPage :kind="String(route.params.kind)" place="console" @summon="openSummon">
    <template #crumb><BackLink :to="{ name: 'FamiliarRuntime' }" :label="t('power.runtime.title')" class="kind-crumb" /></template>
  </KindPage>
</template>

<script setup lang="ts">
import 'virtual:neko-ui-agency.css'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import KindPage from '@/agency/kindpage/KindPage.vue'
import BackLink from '@/components/console/BackLink.vue'
import { provideWords } from '@/agency/words'
import { openSummon } from '@/utils/openAgency'

/** The same page of a kind as in the agency, in the console: reached from the list of the runtimes, and back to it. */
const route = useRoute()
const { t } = useI18n()
provideWords()
</script>

<style scoped>
.kind-crumb { align-self: flex-start; }
</style>
