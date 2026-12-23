<template>
  <NavPage ref="page" class="settings-page" data-testid="settings-common" :items="parts" :label="w('nav.common')" :frozen="leaving">
    <PowerSwitchCard />
    <BuiltinTab :active="!leaving" />
    <PermissionsTab />
    <PluginPushCard />
    <UsageLimitCard />
    <PlacesTab />
    <SettingChangesTab />
  </NavPage>
</template>

<script setup lang="ts">
/** Settings · Common: whether NekoPower is on, what the familiars and the plugins' pushes may do, what it may cost, what it leaves on the disk, and what she changed. */
import { computed, ref } from 'vue'
import NavPage from '@/components/console/NavPage.vue'
import BuiltinTab from '@/components/power/BuiltinTab.vue'
import PermissionsTab from '@/components/power/PermissionsTab.vue'
import PlacesTab from '@/components/power/PlacesTab.vue'
import SettingChangesTab from '@/components/power/SettingChangesTab.vue'
import UsageLimitCard from '@/components/power/UsageLimitCard.vue'
import PluginPushCard from '@/components/settings/PluginPushCard.vue'
import PowerSwitchCard from '@/components/settings/PowerSwitchCard.vue'
import { COMMON_CARDS, cardElementId } from '@/components/settings/cards'
import { useCardFromLink } from '@/components/settings/useCardFromLink'
import { useSettingsWords } from '@/components/settings/words'

const { w } = useSettingsWords()
const page = ref<InstanceType<typeof NavPage> | null>(null)
const { leaving } = useCardFromLink(page, COMMON_CARDS)
const parts = computed(() => COMMON_CARDS.map((id) => ({ id: cardElementId(id), label: w(`cards.${id}`) })))
</script>

<style scoped>
.settings-page { padding-bottom: var(--nk-s-8); }
</style>
