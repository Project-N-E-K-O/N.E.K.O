<template>
  <!-- Putting an exported pack on the market: what becomes public, its title and a few words, and the
       market account it goes out under. -->
  <el-dialog
    v-model="exports.publicationOpen"
    :title="t('knowledge.publishMarket')"
    append-to-body
    width="min(600px, 94vw)"
    :close-on-click-modal="!exports.publishing"
    :close-on-press-escape="!exports.publishing"
    :show-close="!exports.publishing"
  >
    <div class="publish-form">
      <p class="publish-form__name">{{ exports.nameOf(exports.publicationJob) }}</p>
      <KnowledgeNote>{{ t('knowledge.publishDisclosure') }}</KnowledgeNote>
      <el-form label-position="top">
        <el-form-item :label="t('knowledge.publishTitle')">
          <el-input v-model="exports.publicationTitle" :disabled="exports.publicationStarted" maxlength="120" />
        </el-form-item>
        <el-form-item :label="t('knowledge.publishDescription')">
          <el-input v-model="exports.publicationDescription" :disabled="exports.publicationStarted" type="textarea" maxlength="2000" :rows="4" />
        </el-form-item>
        <el-checkbox v-if="exports.publicationMarketReady" v-model="exports.publicationConfirmed" class="publish-form__check" data-testid="knowledge-publish-confirm">
          {{ t('knowledge.publishConfirmation') }}
        </el-checkbox>
      </el-form>
      <p v-if="!exports.publicationMarketReady" class="publish-form__auth" role="status">{{ t(authKey) }}</p>
    </div>
    <template #footer>
      <el-button text :disabled="exports.publishing" @click="exports.publicationOpen = false">{{ t('common.cancel') }}</el-button>
      <el-button
        v-if="exports.publicationMarketReady"
        type="primary"
        :disabled="!exports.publicationConfirmed || !exports.publicationTitle.trim()"
        :loading="exports.publishing"
        @click="exports.publish()"
      >
        {{ t('knowledge.publishMarket') }}
      </el-button>
      <el-button v-else-if="exports.publicationNeedsLogin" type="primary" :loading="exports.marketAuthBusy" @click="exports.startMarketLogin()">
        {{ t('knowledge.loginToMarket') }}
      </el-button>
      <el-button v-else type="primary" :loading="exports.authCheck === 'loading' || exports.marketAuthBusy" @click="exports.checkPublicationAuth()">
        {{ t('common.refresh') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useKnowledgeExports } from '@/composables/useKnowledgeExports'
import KnowledgeNote from './KnowledgeNote.vue'

const { t } = useI18n()
const exports = useKnowledgeExports()

/** How the sign-in to the market stands, while it is not ready to publish. */
const authKey = computed(() => {
  if (exports.authCheck === 'loading') return 'common.loading'
  if (exports.authCheck === 'unpaired') return 'market.pairRequired'
  if (exports.authCheck === 'failed') return 'market.loginFailed'
  return exports.marketAuthStateMessageKey || (exports.marketAuthBusy ? 'market.loginStarted' : 'knowledge.reasons.market_auth_required')
})
</script>

<style scoped>
.publish-form { display: flex; flex-direction: column; gap: var(--nk-s-4); }
.publish-form__name { margin: 0; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow-wrap: anywhere; }
.publish-form :deep(.el-form-item) { margin-bottom: var(--nk-s-4); }
.publish-form__check { height: auto; white-space: normal; }
.publish-form__auth { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
