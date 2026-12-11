<template>
  <SettingCard :id="cardElementId('power')" class="power-switch-card" :class="{ 'is-asking': asking }" :title="w('power.title')">
    <SettingRow :name="w('power.name')" :hint="w('power.hint')">
      <template v-if="powerWarning && !asking" #below>
        <p class="warn" role="status" data-testid="settings-power-warning">{{ powerWarning }}</p>
      </template>
      <!-- The same switch as the star in the titlebar: either shows where the other put it. -->
      <div ref="holder" class="holder">
        <el-switch
          :model-value="powerEnabled === true"
          :disabled="powerEnabled === null"
          :aria-label="w('power.name')"
          data-testid="settings-power"
          @update:model-value="press($event === true)"
        />
        <MotionTransition preset="quiet" mode="out-in">
          <PowerCard v-if="asking" class="ask" from="above-end" :warning="failed" :busy="busy" @sleep="sleep" @close="close" />
        </MotionTransition>
      </div>
    </SettingRow>
  </SettingCard>
</template>

<script setup lang="ts">
/** The switch for all of NekoPower, said in so many words: the one in the titlebar is a star. */
import { defineAsyncComponent, ref, watch } from 'vue'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { usePopCard } from '@/composables/usePopCard'
import { flipPower, powerEnabled, powerWarning } from '@/composables/usePowerState'
import MotionTransition from '@/motion/MotionTransition.vue'
import { cardElementId } from './cards'
import { useSettingsWords } from './words'

const PowerCard = defineAsyncComponent(() => import('@/components/layout/PowerCard.vue'))
const { w } = useSettingsWords()
const { holder, open: asking, close } = usePopCard()
const busy = ref(false)
const failed = ref('')

async function flip(enabled: boolean) {
  busy.value = true
  failed.value = ''
  failed.value = (await flipPower.value?.(enabled)) ?? ''
  busy.value = false
}
// On at once, off only from the card that says what that stops. (Not disabled while it is at it: the keyboard would
// lose its place on it; pressed again, it is not sent twice.)
function press(enabled: boolean) {
  if (enabled) void flip(true)
  else asking.value = !asking.value
}
async function sleep() {
  await flip(false)
  if (!failed.value) close(true)
}
watch(powerEnabled, (now) => { if (now !== true) asking.value = false })
</script>

<style scoped>
/* Over the cards after it while it asks. */
.power-switch-card.is-asking { position: relative; z-index: 2; }
.holder { position: relative; }
.ask { position: absolute; z-index: 1; top: calc(100% + 14px); right: -8px; max-width: calc(100vw - var(--sidebar-collapsed-width) - 2 * var(--console-gutter) - 2 * var(--nk-s-6)); }
.warn { margin: 6px 0 0; color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
</style>
