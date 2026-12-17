<template>
  <NavPage ref="page" class="settings-page" data-testid="settings-advanced" :items="parts" :label="w('nav.advanced')" :frozen="leaving">
    <RoleModelsTab />
    <WindowTab />
    <ChannelsTab />
    <RemoteUnlockCard />
    <McpCard />
    <LandingCard />
    <MirrorsCard />
  </NavPage>
</template>

<script setup lang="ts">
/** Settings · Advanced: models, context, what comes in from outside, projects with code, download mirrors. */
import { computed, ref } from 'vue'
import NavPage from '@/components/console/NavPage.vue'
import ChannelsTab from '@/components/power/ChannelsTab.vue'
import LandingCard from '@/components/power/LandingCard.vue'
import McpCard from '@/components/power/McpCard.vue'
import RemoteUnlockCard from '@/components/power/RemoteUnlockCard.vue'
import RoleModelsTab from '@/components/power/RoleModelsTab.vue'
import WindowTab from '@/components/power/WindowTab.vue'
import MirrorsCard from '@/components/settings/MirrorsCard.vue'
import { ADVANCED_CARDS, cardElementId } from '@/components/settings/cards'
import { useCardFromLink } from '@/components/settings/useCardFromLink'
import { useSettingsWords } from '@/components/settings/words'

const { w } = useSettingsWords()
const page = ref<InstanceType<typeof NavPage> | null>(null)
const { leaving } = useCardFromLink(page, ADVANCED_CARDS)
const parts = computed(() => ADVANCED_CARDS.map((id) => ({ id: cardElementId(id), label: w(`cards.${id}`) })))
</script>

<style scoped>
.settings-page { padding-bottom: var(--nk-s-8); }
</style>
