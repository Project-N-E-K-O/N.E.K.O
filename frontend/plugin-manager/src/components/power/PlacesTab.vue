<template>
  <SettingCard
    ref="card"
    :id="cardElementId('storage')"
    v-loading="loading && !overview && !places.length"
    :title="w('cards.storage')"
    :hint="w('storage.hint')"
    class="storage-panel"
    data-testid="storage-panel"
  >
    <template #aside>
      <el-button size="small" :loading="loading" data-testid="storage-refresh" @click="reloadFresh">{{ w('storage.list.rescan') }}</el-button>
    </template>

    <el-alert v-if="error" :title="error" type="error" :closable="true" show-icon class="block" data-testid="storage-error" @close="error = ''" />
    <el-alert
      v-if="banner"
      :title="banner.text"
      :type="banner.type"
      :closable="true"
      show-icon
      class="block"
      data-testid="storage-banner"
      @close="banner = null"
    />

    <!-- Full disk space management (on hosts with /console/storage) -->
    <template v-if="overview">
      <div class="overview" data-testid="storage-overview">
        <dl class="figures">
          <div class="figure" data-testid="kpi-total">
            <dt>{{ w('storage.used') }}</dt>
            <dd>{{ formatMaybeBound(overview.total_bytes, overview.total_whole) }}</dd>
          </div>
          <div class="figure" data-testid="kpi-reclaimable">
            <dt>{{ w('storage.reclaimable') }}</dt>
            <dd>{{ formatBytes(overview.reclaimable_bytes) }}</dd>
          </div>
          <div class="figure" :class="{ 'figure--warn': diskLow }" data-testid="kpi-disk">
            <dt>{{ w('storage.free') }}</dt>
            <dd>{{ overview.disk ? formatBytes(overview.disk.free) : '—' }}</dd>
          </div>
        </dl>
        <el-button
          :disabled="cleaning || staleSummary.totalCount === 0"
          data-testid="clean-all-stale"
          @click="askCleanAllStale"
        >
          {{ staleSummary.totalCount > 0
            ? w('storage.clean', { count: staleSummary.totalCount, size: formatBytes(staleSummary.bytes) })
            : w('storage.cleanNone') }}
        </el-button>
      </div>
      <p v-if="!overview.total_whole" class="say">{{ w('storage.list.partialScanNote') }}</p>

      <ConsoleFold :title="w('storage.auto')" :hint="w('storage.autoOn', { count: autoOn })" data-testid="storage-policy">
        <SettingRow compact :name="w('storage.autoWorkDirs')" :hint="w('storage.autoWorkDirsHint')" :more="w('storage.list.policy.workDirsHint')" :more-label="w('more')">
          <el-input-number
            v-model="policyDraft.work_dir_kept_days"
            class="days"
            :controls="false"
            :min="overview.settings.min_days"
            :max="overview.settings.max_days"
            :step="1"
            :precision="0"
            :disabled="!policyDraft.auto_clean_work_dirs || savingPolicy"
            :aria-label="`${w('storage.autoWorkDirs')} (${w('storage.days')})`"
            data-testid="policy-workdirs-days"
          />
          <span class="unit">{{ w('storage.days') }}</span>
          <el-switch
            v-model="policyDraft.auto_clean_work_dirs"
            :disabled="savingPolicy"
            :aria-label="w('storage.autoWorkDirs')"
            data-testid="policy-workdirs-enabled"
          />
        </SettingRow>
        <SettingRow compact :name="w('storage.autoWorktrees')" :hint="w('storage.autoWorktreesHint')" :more="w('storage.list.policy.worktreesHint')" :more-label="w('more')">
          <el-input-number
            v-model="policyDraft.worktree_kept_days"
            class="days"
            :controls="false"
            :min="overview.settings.min_days"
            :max="overview.settings.max_days"
            :step="1"
            :precision="0"
            :disabled="!policyDraft.auto_clean_worktrees || savingPolicy"
            :aria-label="`${w('storage.autoWorktrees')} (${w('storage.days')})`"
            data-testid="policy-worktrees-days"
          />
          <span class="unit">{{ w('storage.days') }}</span>
          <el-switch
            v-model="policyDraft.auto_clean_worktrees"
            :disabled="savingPolicy"
            :aria-label="w('storage.autoWorktrees')"
            data-testid="policy-worktrees-enabled"
          />
        </SettingRow>
        <p class="say">{{ w('storage.list.policy.protectedNote', { days: overview.settings.transcript_kept_days }) }}</p>
        <div class="end">
          <el-button type="primary" plain size="small" :loading="savingPolicy" :disabled="!policyDirty" data-testid="policy-save" @click="savePolicy">{{ w('storage.list.policy.save') }}</el-button>
          <el-button size="small" :disabled="savingPolicy || policyIsDefault" data-testid="policy-reset" @click="resetPolicy">{{ w('storage.list.policy.reset') }}</el-button>
          <span v-if="policyNote" class="say" role="status" data-testid="policy-note">{{ policyNote }}</span>
        </div>
      </ConsoleFold>

      <ConsoleFold :title="w('storage.items')" :hint="w('storage.itemsHint')" data-testid="storage-workspace">
        <!-- How the space is shared out; the parts that can be cleaned lead to their list. -->
        <div class="breakdown" data-testid="storage-breakdown">
          <div class="bar-track" role="img" :aria-label="w('storage.list.breakdownLabel')">
            <div
              v-for="seg in barSegments"
              :key="seg.key"
              class="bar-segment"
              :style="{ flexGrow: seg.bytes, backgroundColor: categoryColor(seg.key) }"
              :title="`${categoryLabel(seg.key)}: ${formatMaybeBound(seg.bytes, seg.bytes_whole)}`"
            />
          </div>
          <div class="legend">
            <component
              :is="isJumpableCategory(cat.key) ? 'button' : 'span'"
              v-for="cat in overview.categories"
              :key="cat.key"
              :type="isJumpableCategory(cat.key) ? 'button' : undefined"
              class="legend-item"
              :class="{ 'is-clickable': isJumpableCategory(cat.key) }"
              :data-category="cat.key"
              @click="jumpToCategory(cat.key)"
            >
              <span class="dot" :style="{ backgroundColor: categoryColor(cat.key) }" aria-hidden="true" />
              <span>{{ categoryLabel(cat.key) }}</span>
              <span class="legend-size">{{ formatMaybeBound(cat.bytes, cat.bytes_whole) }}</span>
            </component>
          </div>
        </div>

        <SectionTabs :model-value="section" :items="sections" :label="w('storage.items')" id-prefix="storage" class="lists-tabs" @update:model-value="section = $event as SectionTab" />
        <div id="storage-panel" class="lists" role="tabpanel" :aria-labelledby="`storage-tab-${section}`">
          <MotionTransition preset="page" :side="listSide">
            <!-- Tab A: Worktrees -->
            <div v-if="section === 'worktrees'" key="worktrees" class="tab-body" data-testid="section-worktrees">
              <p class="say">{{ w('storage.list.worktrees.hint') }}</p>

              <div class="toolbar">
                <div class="filter-group" role="group">
                  <button
                    v-for="opt in wtFilterOptions"
                    :key="opt.value"
                    type="button"
                    class="filter-chip"
                    :class="{ 'is-active': wtFilter === opt.value }"
                    :data-testid="`wt-filter-${opt.value}`"
                    @click="wtFilter = opt.value"
                  >
                    {{ opt.label }} <span class="chip-count">{{ opt.count }}</span>
                  </button>
                </div>

                <div class="toolbar-right">
                  <el-select v-model="wtSort" size="small" class="sort-select" data-testid="wt-sort">
                    <el-option value="size" :label="w('storage.list.sort.size')" />
                    <el-option value="oldest" :label="w('storage.list.sort.oldest')" />
                  </el-select>
                </div>
              </div>

              <div v-if="filteredWorktrees.length" class="bulk-bar">
                <el-checkbox
                  :model-value="allVisibleWorktreesSelected"
                  :indeterminate="someVisibleWorktreesSelected"
                  :disabled="visibleCleanableWorktrees.length === 0"
                  data-testid="wt-select-all"
                  @change="toggleSelectAllWorktrees"
                >
                  {{ w('storage.list.selectCleanable', { count: visibleCleanableWorktrees.length }) }}
                </el-checkbox>
                <div class="bulk-actions">
                  <el-button
                    v-if="staleWorktrees.length"
                    size="small"
                    plain
                    :disabled="cleaning"
                    data-testid="wt-clean-stale"
                    @click="askCleanWorktrees(staleWorktrees)"
                  >
                    {{ w('storage.list.worktrees.cleanStale', { count: staleWorktrees.length }) }}
                  </el-button>
                  <el-button
                    size="small"
                    plain
                    :disabled="cleaning || selectedWorktreeItems.length === 0"
                    data-testid="clean-selected-worktrees"
                    @click="askCleanWorktrees(selectedWorktreeItems)"
                  >
                    {{ selectedWorktreeItems.length
                      ? w('storage.list.cleanSelectedWithSize', { count: selectedWorktreeItems.length, size: formatBytes(selectedWorktreeBytes) })
                      : w('storage.list.cleanSelected') }}
                  </el-button>
                </div>
              </div>

              <div v-if="!filteredWorktrees.length" class="empty-state" data-testid="wt-empty">
                {{ overview.worktrees.length
                  ? w('storage.list.noMatches')
                  : w('storage.list.worktrees.empty') }}
              </div>

              <div v-else class="item-list">
                <div
                  v-for="item in filteredWorktrees"
                  :key="item.id"
                  class="item-row"
                  :class="{ 'item-row--muted': !item.can_clean }"
                  :data-worktree="item.id"
                >
                  <el-checkbox
                    class="item-check"
                    :model-value="selectedWorktrees.includes(item.id)"
                    :disabled="!item.can_clean"
                    @change="toggleWorktree(item.id, Boolean($event))"
                  />
                  <div class="item-main">
                    <div class="item-head">
                      <el-tag size="small" :type="worktreeTagType(item.state)" effect="light">
                        {{ worktreeStateLabel(item.state) }}
                      </el-tag>
                      <el-tag v-if="item.project" size="small" effect="plain">{{ item.project }}</el-tag>
                      <el-tag v-if="item.stale" size="small" type="warning" effect="plain">
                        {{ item.state === 'discarding' ? w('storage.list.badges.retryPending') : w('storage.list.badges.stale') }}
                      </el-tag>
                      <span class="item-title">{{ worktreeTitle(item) }}</span>
                    </div>
                    <div class="item-meta">
                      <span v-if="worktreeReasonLabel(item)">{{ worktreeReasonLabel(item) }}</span>
                      <span v-if="item.conflicts.length" class="meta-warn">
                        {{ t(item.reason === 'skipped' ? 'power.trees.skippedFiles' : 'power.trees.conflicts', {
                          files: item.conflicts.slice(0, 3).join(', '),
                        }) }}
                        <template v-if="item.conflicts.length > 3">
                          {{ t('power.trees.conflictsMore', { count: item.conflicts.length - 3 }) }}
                        </template>
                      </span>
                      <span>{{ w('storage.list.updatedAt', { time: formatTime(item.updated_at) }) }}</span>
                    </div>
                    <div class="item-path">{{ item.workdir || item.path }}</div>
                  </div>
                  <div class="item-aside">
                    <span class="item-size">
                      {{ item.exists ? formatMaybeBound(item.bytes, item.bytes_whole) : t('power.runtime.places.missing') }}
                    </span>
                    <div class="item-actions">
                      <el-button
                        v-if="item.can_land"
                        size="small"
                        type="primary"
                        plain
                        :loading="landingId === item.id"
                        :disabled="cleaning || landingId !== ''"
                        :data-testid="`worktree-land-${item.id}`"
                        @click="mergeWorktree(item)"
                      >
                        {{ t('power.trees.land') }}
                      </el-button>
                      <el-button
                        v-if="item.exists"
                        size="small"
                        :loading="opening === `worktree:${item.id}`"
                        :data-testid="`worktree-open-${item.id}`"
                        @click="openItem('worktree', item.id)"
                      >
                        {{ w('storage.list.open') }}
                      </el-button>
                      <el-button
                        v-if="item.can_clean"
                        size="small"
                        :disabled="cleaning"
                        :data-testid="`worktree-clean-${item.id}`"
                        @click="askCleanWorktrees([item])"
                      >
                        {{ item.state === 'discarding' ? w('storage.list.retryClean') : w('storage.list.clean') }}
                      </el-button>
                      <span v-else class="in-use-label">{{ w('storage.list.badges.inUse') }}</span>
                    </div>
                  </div>
                </div>
              </div>

              <p v-if="overview.worktrees_more > 0" class="say">
                {{ w('storage.list.moreHidden', { count: overview.worktrees_more }) }}
              </p>
            </div>

            <!-- Tab B: Task Working Folders -->
            <div v-else-if="section === 'work_dirs'" key="work_dirs" class="tab-body" data-testid="section-workdirs">
              <p class="say">{{ w('storage.list.workDirs.hint') }}</p>

              <div class="toolbar">
                <div class="filter-group" role="group">
                  <button
                    v-for="opt in wdFilterOptions"
                    :key="opt.value"
                    type="button"
                    class="filter-chip"
                    :class="{ 'is-active': wdFilter === opt.value }"
                    :data-testid="`wd-filter-${opt.value}`"
                    @click="wdFilter = opt.value"
                  >
                    {{ opt.label }} <span class="chip-count">{{ opt.count }}</span>
                  </button>
                </div>

                <div class="toolbar-right">
                  <el-select v-model="wdSort" size="small" class="sort-select" data-testid="wd-sort">
                    <el-option value="size" :label="w('storage.list.sort.size')" />
                    <el-option value="oldest" :label="w('storage.list.sort.oldest')" />
                  </el-select>
                </div>
              </div>

              <div v-if="filteredWorkDirs.length" class="bulk-bar">
                <el-checkbox
                  :model-value="allVisibleWorkDirsSelected"
                  :indeterminate="someVisibleWorkDirsSelected"
                  :disabled="visibleCleanableWorkDirs.length === 0"
                  data-testid="wd-select-all"
                  @change="toggleSelectAllWorkDirs"
                >
                  {{ w('storage.list.selectCleanable', { count: visibleCleanableWorkDirs.length }) }}
                </el-checkbox>
                <div class="bulk-actions">
                  <el-button
                    v-if="emptyCleanableWorkDirs.length"
                    size="small"
                    plain
                    :disabled="cleaning"
                    data-testid="clean-empty-workdirs"
                    @click="askCleanWorkDirs(emptyCleanableWorkDirs)"
                  >
                    {{ w('storage.list.workDirs.cleanEmpty', { count: emptyCleanableWorkDirs.length }) }}
                  </el-button>
                  <el-button
                    v-if="staleWorkDirs.length"
                    size="small"
                    plain
                    :disabled="cleaning"
                    data-testid="wd-clean-stale"
                    @click="askCleanWorkDirs(staleWorkDirs)"
                  >
                    {{ w('storage.list.workDirs.cleanStale', { count: staleWorkDirs.length }) }}
                  </el-button>
                  <el-button
                    size="small"
                    plain
                    :disabled="cleaning || selectedWorkDirItems.length === 0"
                    data-testid="clean-selected-workdirs"
                    @click="askCleanWorkDirs(selectedWorkDirItems)"
                  >
                    {{ selectedWorkDirItems.length
                      ? w('storage.list.cleanSelectedWithSize', { count: selectedWorkDirItems.length, size: formatBytes(selectedWorkDirBytes) })
                      : w('storage.list.cleanSelected') }}
                  </el-button>
                </div>
              </div>

              <div v-if="!filteredWorkDirs.length" class="empty-state" data-testid="wd-empty">
                {{ overview.work_dirs.length
                  ? w('storage.list.noMatches')
                  : w('storage.list.workDirs.empty') }}
              </div>

              <div v-else class="item-list">
                <div
                  v-for="item in filteredWorkDirs"
                  :key="item.id"
                  class="item-row"
                  :class="{ 'item-row--muted': !item.can_clean }"
                  :data-work-dir="item.id"
                >
                  <el-checkbox
                    class="item-check"
                    :model-value="selectedWorkDirs.includes(item.id)"
                    :disabled="!item.can_clean"
                    @change="toggleWorkDir(item.id, Boolean($event))"
                  />
                  <div class="item-main">
                    <div class="item-head">
                      <el-tag size="small" effect="plain">
                        {{ item.project === '_daily' ? t('power.home.loose') : item.project }}
                      </el-tag>
                      <el-tag v-if="item.scope === 'project'" size="small" type="info" effect="light">
                        {{ w('storage.list.badges.projectDefault') }}
                      </el-tag>
                      <el-tag v-if="item.referenced_by_project" size="small" type="warning" effect="plain">
                        {{ w('storage.list.badges.projectRef') }}
                      </el-tag>
                      <el-tag v-if="item.session_status === 'orphan'" size="small" type="danger" effect="light">
                        {{ w('storage.list.badges.orphan') }}
                      </el-tag>
                      <el-tag v-if="item.in_use" size="small" type="success" effect="light">
                        {{ w('storage.list.badges.inUse') }}
                      </el-tag>
                      <el-tag v-else-if="item.empty" size="small" type="info" effect="plain">
                        {{ w('storage.list.badges.emptyDir') }}
                      </el-tag>
                      <el-tag v-else-if="item.stale" size="small" type="warning" effect="plain">
                        {{ w('storage.list.badges.stale') }}
                      </el-tag>
                      <span class="item-title">{{ workDirTitle(item) }}</span>
                    </div>
                    <div class="item-meta">
                      <span>{{ w('storage.list.workDirs.fileCount', { count: item.file_count }) }}</span>
                      <span>{{ w('storage.list.lastActiveAt', { time: formatTime(item.last_active_at) }) }}</span>
                    </div>
                    <div class="item-path">{{ item.path }}</div>
                  </div>
                  <div class="item-aside">
                    <span class="item-size">{{ formatMaybeBound(item.bytes, item.bytes_whole) }}</span>
                    <div class="item-actions">
                      <el-button
                        size="small"
                        :loading="opening === `work_dir:${item.id}`"
                        :data-testid="`workdir-open-${item.id}`"
                        @click="openItem('work_dir', item.id)"
                      >
                        {{ w('storage.list.open') }}
                      </el-button>
                      <el-button
                        size="small"
                        :disabled="!item.can_clean || cleaning"
                        :data-testid="`workdir-clean-${item.id}`"
                        @click="askCleanWorkDirs([item])"
                      >
                        {{ w('storage.list.clean') }}
                      </el-button>
                    </div>
                  </div>
                </div>
              </div>

              <p v-if="overview.work_dirs_more > 0" class="say">
                {{ w('storage.list.moreHidden', { count: overview.work_dirs_more }) }}
              </p>
            </div>

            <!-- Tab C: Transcripts & Tool Outputs -->
            <div v-else key="transcripts" class="tab-body" data-testid="section-transcripts">
              <p class="say">
                {{ w('storage.list.transcripts.hint', {
                  sessions: overview.transcripts.sessions,
                  size: formatMaybeBound(overview.transcripts.bytes, overview.transcripts.bytes_whole),
                  days: overview.settings.transcript_kept_days,
                }) }}
              </p>
              <SettingRow
                compact
                :name="`${w('storage.list.transcripts.expiredTitle')} · ${formatBytes(overview.transcripts.expired_bytes)}`"
                :hint="w('storage.list.transcripts.expiredHint', {
                  count: overview.transcripts.expired_count,
                  days: overview.settings.transcript_kept_days,
                })"
                data-testid="transcripts-expired-card"
              >
                <el-button
                  size="small"
                  :disabled="cleaning || overview.transcripts.expired_count === 0"
                  data-testid="clean-expired-transcripts"
                  @click="askCleanTranscripts('expired')"
                >
                  {{ w('storage.list.clean') }}
                </el-button>
              </SettingRow>
              <SettingRow
                compact
                :name="`${w('storage.list.transcripts.outputsTitle')} · ${formatBytes(overview.transcripts.outputs_bytes)}`"
                :hint="w('storage.list.transcripts.outputsHint', { count: overview.transcripts.outputs_count })"
                data-testid="transcripts-outputs-card"
              >
                <el-button
                  size="small"
                  :disabled="cleaning || overview.transcripts.outputs_count === 0"
                  data-testid="clean-output-caches"
                  @click="askCleanTranscripts('outputs')"
                >
                  {{ w('storage.list.clean') }}
                </el-button>
              </SettingRow>
            </div>
          </MotionTransition>

          <!-- What the familiars handed over lies in both the working folders and the sessions' output: of neither tab -->
          <SettingRow
            compact
            class="handed"
            :name="`${w('storage.list.transcripts.handedTitle')} · ${formatBytes(overview.handed.bytes)}`"
            :hint="w('storage.list.transcripts.handedHint', { count: overview.handed.count })"
            data-testid="handed-files-card"
          >
            <el-button
              size="small"
              :disabled="cleaning || overview.handed.count === 0"
              data-testid="clean-handed-files"
              @click="askCleanHanded"
            >
              {{ w('storage.list.clean') }}
            </el-button>
          </SettingRow>
        </div>
      </ConsoleFold>
    </template>

    <!-- Where everything is (also all there is on an older host) -->
    <ConsoleFold
      v-if="places.length"
      :title="w('storage.places')"
      :hint="w('storage.placesHint')"
      :start-open="!overview"
      data-testid="places-list"
    >
      <p class="say">{{ t('power.runtime.places.hint') }}</p>
      <SettingRow v-for="place in places" :key="place.key" compact :data-place="place.key">
        <template #name>{{ placeLabel(place.key) }}<span class="size">{{ holds(place) }}</span></template>
        <template #hint><span class="path">{{ place.path }}</span></template>
        <el-button v-if="place.exists" size="small" :loading="opening === `place:${place.key}`" @click="openHostPlace(place.key)">
          {{ t('power.runtime.places.open') }}
        </el-button>
      </SettingRow>
    </ConsoleFold>

    <!-- Confirmation dialog for all destructive cleanup actions -->
    <el-dialog
      v-model="confirmOpen"
      :title="pending?.title ?? ''"
      width="520px"
      append-to-body
      data-testid="storage-confirm-dialog"
    >
      <template v-if="pending">
        <p class="confirm-desc">{{ pending.description }}</p>
        <div v-for="(warn, idx) in pending.warnings" :key="idx" class="confirm-warn" data-testid="storage-confirm-warn">
          {{ warn }}
        </div>
        <ul v-if="pending.items.length" class="confirm-list" :class="{ 'confirm-list--names': pending.handed }">
          <!-- (Of what was handed over, every name: it is the last look at them.) -->
          <li v-for="entry in pending.handed ? pending.items : pending.items.slice(0, PREVIEW_LIMIT)" :key="entry.id">
            <div class="confirm-list__row">
              <strong class="confirm-list__name">{{ entry.label }}</strong>
              <span v-if="entry.size" class="confirm-list__size">{{ entry.size }}</span>
            </div>
            <div v-if="entry.path" class="confirm-list__path">{{ entry.path }}</div>
          </li>
        </ul>
        <p v-if="!pending.handed && pending.items.length > PREVIEW_LIMIT" class="muted">
          {{ w('storage.list.confirm.andMore', { count: pending.items.length - PREVIEW_LIMIT }) }}
        </p>
      </template>
      <template #footer>
        <el-button text :disabled="cleaning" @click="confirmOpen = false">{{ t('common.cancel') }}</el-button>
        <el-button
          type="danger"
          :loading="cleaning"
          data-testid="storage-confirm-submit"
          @click="runConfirmedClean"
        >
          {{ w('storage.list.confirm.proceed') }}
        </el-button>
      </template>
    </el-dialog>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  cleanTranscripts,
  cleanWorkDirs,
  cleanWorktrees,
  getPlaces,
  getStorage,
  landWorktree,
  openPlace,
  openStorageItem,
  setStorageSettings,
} from '@/api/console'
import type {
  Landing,
  Place,
  StorageCategoryKey,
  StorageOpenKind,
  StorageOverview,
  StorageSettingsValues,
  StorageWorkDir,
  StorageWorktree,
  TranscriptCleanMode,
} from '@/api/console'
import ConsoleFold from '@/components/console/ConsoleFold.vue'
import SectionTabs from '@/components/console/SectionTabs.vue'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useWhenSeen } from '@/components/settings/useWhenSeen'
import { useSettingsWords } from '@/components/settings/words'
import { announceDiskSpaceChanged } from '@/composables/diskSpaceSignal'
import MotionTransition from '@/motion/MotionTransition.vue'
import { describeConsoleError, formatBytes } from './powerFormat'

type SectionTab = 'worktrees' | 'work_dirs' | 'transcripts'
type WorktreeFilter = 'all' | 'cleanable' | 'stale' | 'active'
type WorkDirFilter = 'all' | 'cleanable' | 'stale' | 'empty' | 'in_use'
type SortKey = 'size' | 'oldest'

interface PendingClean {
  title: string
  description: string
  warnings: string[]
  items: Array<{ id: string; label: string; path?: string; size?: string }>
  wtIds: string[]
  wdIds: string[]
  transcriptMode: TranscriptCleanMode | null
  /** What was handed over, as it was counted for this dialog: only that goes, whatever came since. */
  handed?: { upto: number; ids: string[] }
  wtBytes?: number
  wdBytes?: number
  trBytes?: number
  trCount?: number
}

const PREVIEW_LIMIT = 8

const CATEGORY_COLORS: Record<string, string> = {
  worktrees: 'var(--nk-primary)',
  work_dirs: 'var(--nk-pink)',
  transcripts: 'color-mix(in srgb, var(--nk-primary) 50%, var(--nk-ok))',
  space: 'var(--nk-ok)',
  dsh: 'var(--nk-warn)',
  browser_profile: 'color-mix(in srgb, var(--nk-primary) 45%, var(--nk-pink))',
  other: 'var(--nk-ink-3)',
}

const { t, te } = useI18n()
const { w } = useSettingsWords()

const card = ref<InstanceType<typeof SettingCard> | null>(null)
const overview = ref<StorageOverview | null>(null)
const places = ref<Place[]>([])
const loading = ref(false)
const opening = ref('')
const landingId = ref('')
const cleaning = ref(false)
const savingPolicy = ref(false)
const error = ref('')
const banner = ref<{ type: 'success' | 'warning'; text: string } | null>(null)
const policyNote = ref('')

const section = ref<SectionTab>('worktrees')
const hasPickedInitialTab = ref(false)
const wtFilter = ref<WorktreeFilter>('all')
const wtSort = ref<SortKey>('size')
const wdFilter = ref<WorkDirFilter>('all')
const wdSort = ref<SortKey>('size')

const selectedWorktrees = ref<string[]>([])
const selectedWorkDirs = ref<string[]>([])

const confirmOpen = ref(false)
const pending = ref<PendingClean | null>(null)

const policyDraft = reactive<StorageSettingsValues>({
  auto_clean_work_dirs: true,
  work_dir_kept_days: 30,
  auto_clean_worktrees: true,
  worktree_kept_days: 14,
})

// -- Formatting helpers ------------------------------------------------------

function formatMaybeBound(bytes: number | null | undefined, whole: boolean): string {
  const size = formatBytes(bytes)
  if (!size) return '—'
  return whole ? size : t('power.runtime.places.atLeast', { size })
}

function holds(place: Place): string {
  if (!place.exists) return t('power.runtime.places.missing')
  return formatMaybeBound(place.bytes, place.bytes_whole)
}

function placeLabel(key: string): string {
  const i18nKey = `power.runtime.places.keys.${key}`
  return te(i18nKey) ? t(i18nKey) : key
}

function categoryColor(key: StorageCategoryKey): string {
  return CATEGORY_COLORS[key] ?? 'var(--nk-ink-3)'
}

function categoryLabel(key: StorageCategoryKey): string {
  const said = w(`storage.list.categories.${key}`)
  return said.startsWith('storage.') ? key : said
}

function isJumpableCategory(key: StorageCategoryKey): key is SectionTab {
  return key === 'worktrees' || key === 'work_dirs' || key === 'transcripts'
}

function jumpToCategory(key: StorageCategoryKey) {
  if (isJumpableCategory(key)) section.value = key
}

function formatTime(ts: number | null | undefined): string {
  if (!ts || !Number.isFinite(ts)) return '—'
  const date = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function worktreeStateLabel(state: string): string {
  if (state === 'orphan') return w('storage.list.worktrees.states.orphan')
  if (state === 'discarding') return w('storage.list.worktrees.states.discarding')
  const key = `power.trees.states.${state}`
  return te(key) ? t(key) : state
}

function worktreeTagType(state: string): 'warning' | 'danger' | 'info' | 'primary' {
  if (state === 'unlanded' || state === 'orphan') return 'danger'
  if (state === 'held' || state === 'discarding') return 'warning'
  if (state === 'kept') return 'info'
  return 'primary'
}

function worktreeReasonLabel(item: StorageWorktree): string {
  if (!item.reason || item.reason === 'ask') return ''
  const key = `power.trees.reasons.${item.reason}`
  return te(key) ? t(key) : item.reason
}

function worktreeTitle(item: StorageWorktree): string {
  const parts = [item.session_name, item.title].filter(Boolean)
  if (parts.length) return parts.join(' · ')
  return item.kind === 'orphan' ? `${w('storage.list.worktrees.orphanPrefix')} ${item.id}` : item.id
}

function workDirTitle(item: StorageWorkDir): string {
  if (item.scope === 'project') {
    return item.title || w('storage.list.workDirs.projectDefaultName', { project: item.project })
  }
  const parts = [item.session_name, item.title].filter(Boolean)
  return parts.length ? parts.join(' · ') : (item.session_id || item.id)
}

// -- Derived metrics & filters ----------------------------------------------

const barSegments = computed(() => (overview.value?.categories ?? []).filter(cat => cat.bytes > 0))

const diskUsedPercent = computed(() => {
  const disk = overview.value?.disk
  if (!disk || disk.total <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((disk.used / disk.total) * 100)))
})

const diskLow = computed(() => {
  const disk = overview.value?.disk
  if (!disk) return false
  // How much is too little is the service's to say.
  return (disk.level ?? 'ok') !== 'ok' || diskUsedPercent.value >= 90
})

/** How many of the two automatic cleanups are on (as saved). */
const autoOn = computed(() => {
  const settings = overview.value?.settings
  return settings ? Number(settings.auto_clean_work_dirs) + Number(settings.auto_clean_worktrees) : 0
})

// The three lists of what can be cleaned, one shown at a time; the next one comes in from its tab's side.
const sections = computed(() => [
  { id: 'worktrees', label: w('storage.list.tabs.worktrees'), count: overview.value?.worktrees.length },
  { id: 'work_dirs', label: w('storage.list.tabs.workDirs'), count: overview.value?.work_dirs.length },
  { id: 'transcripts', label: w('storage.list.tabs.transcripts') },
])
const listSide = ref(1)
watch(section, (now, before) => {
  const at = (id: string) => sections.value.findIndex((entry) => entry.id === id)
  listSide.value = Math.sign(at(now) - at(before)) || 1
}, { flush: 'sync' })

const allWorktrees = computed(() => overview.value?.worktrees ?? [])
const allWorkDirs = computed(() => overview.value?.work_dirs ?? [])

const cleanableWorktrees = computed(() => allWorktrees.value.filter(w => w.can_clean))
const staleWorktrees = computed(() => allWorktrees.value.filter(w => w.stale && w.can_clean))
const activeWorktrees = computed(() => allWorktrees.value.filter(w => !w.can_clean))

const cleanableWorkDirs = computed(() => allWorkDirs.value.filter(d => d.can_clean))
const staleWorkDirs = computed(() => allWorkDirs.value.filter(d => d.stale && d.can_clean))
const emptyCleanableWorkDirs = computed(() => allWorkDirs.value.filter(d => d.empty && d.can_clean))
const inUseWorkDirs = computed(() => allWorkDirs.value.filter(d => d.in_use))

const staleSummary = computed(() => {
  const wtBytes = staleWorktrees.value.reduce((acc, item) => acc + (item.bytes || 0), 0)
  const wdBytes = staleWorkDirs.value.reduce((acc, item) => acc + (item.bytes || 0), 0)
  const expCount = overview.value?.transcripts.expired_count ?? 0
  const expBytes = overview.value?.transcripts.expired_bytes ?? 0
  return {
    wtIds: staleWorktrees.value.map(w => w.id),
    wdIds: staleWorkDirs.value.map(d => d.id),
    expiredTranscripts: expCount,
    totalCount: staleWorktrees.value.length + staleWorkDirs.value.length + expCount,
    bytes: wtBytes + wdBytes + expBytes,
  }
})

const wtFilterOptions = computed<Array<{ value: WorktreeFilter; label: string; count: number }>>(() => [
  { value: 'all', label: w('storage.list.filters.all'), count: allWorktrees.value.length },
  { value: 'cleanable', label: w('storage.list.filters.cleanable'), count: cleanableWorktrees.value.length },
  { value: 'stale', label: w('storage.list.filters.stale'), count: staleWorktrees.value.length },
  { value: 'active', label: w('storage.list.filters.active'), count: activeWorktrees.value.length },
])

const wdFilterOptions = computed<Array<{ value: WorkDirFilter; label: string; count: number }>>(() => [
  { value: 'all', label: w('storage.list.filters.all'), count: allWorkDirs.value.length },
  { value: 'cleanable', label: w('storage.list.filters.cleanable'), count: cleanableWorkDirs.value.length },
  { value: 'stale', label: w('storage.list.filters.stale'), count: staleWorkDirs.value.length },
  { value: 'empty', label: w('storage.list.filters.empty'), count: emptyCleanableWorkDirs.value.length },
  { value: 'in_use', label: w('storage.list.filters.inUse'), count: inUseWorkDirs.value.length },
])

const filteredWorktrees = computed(() => {
  const list = allWorktrees.value.filter(item => {
    if (wtFilter.value === 'cleanable') return item.can_clean
    if (wtFilter.value === 'stale') return item.stale && item.can_clean
    if (wtFilter.value === 'active') return !item.can_clean
    return true
  })
  return [...list].sort((a, b) => {
    if (wtSort.value === 'oldest') {
      return (a.updated_at ?? 0) - (b.updated_at ?? 0) || (b.bytes - a.bytes)
    }
    return (b.bytes - a.bytes) || ((a.updated_at ?? 0) - (b.updated_at ?? 0))
  })
})

const filteredWorkDirs = computed(() => {
  const list = allWorkDirs.value.filter(item => {
    if (wdFilter.value === 'cleanable') return item.can_clean
    if (wdFilter.value === 'stale') return item.stale && item.can_clean
    if (wdFilter.value === 'empty') return item.empty && item.can_clean
    if (wdFilter.value === 'in_use') return item.in_use
    return true
  })
  return [...list].sort((a, b) => {
    if (wdSort.value === 'oldest') {
      return (a.last_active_at ?? 0) - (b.last_active_at ?? 0) || (b.bytes - a.bytes)
    }
    return (b.bytes - a.bytes) || ((a.last_active_at ?? 0) - (b.last_active_at ?? 0))
  })
})

// -- Selection helpers -------------------------------------------------------

const visibleCleanableWorktrees = computed(() => filteredWorktrees.value.filter(w => w.can_clean))
const selectedWorktreeItems = computed(() => allWorktrees.value.filter(w => w.can_clean && selectedWorktrees.value.includes(w.id)))
const selectedWorktreeBytes = computed(() => selectedWorktreeItems.value.reduce((acc, w) => acc + (w.bytes || 0), 0))
const allVisibleWorktreesSelected = computed(() =>
  visibleCleanableWorktrees.value.length > 0 && visibleCleanableWorktrees.value.every(w => selectedWorktrees.value.includes(w.id)),
)
const someVisibleWorktreesSelected = computed(() =>
  visibleCleanableWorktrees.value.some(w => selectedWorktrees.value.includes(w.id)) && !allVisibleWorktreesSelected.value,
)

const visibleCleanableWorkDirs = computed(() => filteredWorkDirs.value.filter(d => d.can_clean))
const selectedWorkDirItems = computed(() => allWorkDirs.value.filter(d => d.can_clean && selectedWorkDirs.value.includes(d.id)))
const selectedWorkDirBytes = computed(() => selectedWorkDirItems.value.reduce((acc, d) => acc + (d.bytes || 0), 0))
const allVisibleWorkDirsSelected = computed(() =>
  visibleCleanableWorkDirs.value.length > 0 && visibleCleanableWorkDirs.value.every(d => selectedWorkDirs.value.includes(d.id)),
)
const someVisibleWorkDirsSelected = computed(() =>
  visibleCleanableWorkDirs.value.some(d => selectedWorkDirs.value.includes(d.id)) && !allVisibleWorkDirsSelected.value,
)

function toggleWorktree(id: string, checked: boolean) {
  if (checked) {
    if (!selectedWorktrees.value.includes(id)) selectedWorktrees.value = [...selectedWorktrees.value, id]
  } else {
    selectedWorktrees.value = selectedWorktrees.value.filter(x => x !== id)
  }
}

function toggleSelectAllWorktrees(checked: string | number | boolean) {
  const visibleIds = visibleCleanableWorktrees.value.map(w => w.id)
  if (checked === true) {
    selectedWorktrees.value = Array.from(new Set([...selectedWorktrees.value, ...visibleIds]))
  } else {
    const drop = new Set(visibleIds)
    selectedWorktrees.value = selectedWorktrees.value.filter(id => !drop.has(id))
  }
}

function toggleWorkDir(id: string, checked: boolean) {
  if (checked) {
    if (!selectedWorkDirs.value.includes(id)) selectedWorkDirs.value = [...selectedWorkDirs.value, id]
  } else {
    selectedWorkDirs.value = selectedWorkDirs.value.filter(x => x !== id)
  }
}

function toggleSelectAllWorkDirs(checked: string | number | boolean) {
  const visibleIds = visibleCleanableWorkDirs.value.map(d => d.id)
  if (checked === true) {
    selectedWorkDirs.value = Array.from(new Set([...selectedWorkDirs.value, ...visibleIds]))
  } else {
    const drop = new Set(visibleIds)
    selectedWorkDirs.value = selectedWorkDirs.value.filter(id => !drop.has(id))
  }
}

// -- Policy draft helpers ----------------------------------------------------

function syncPolicyDraft(settings: StorageSettingsValues) {
  policyDraft.auto_clean_work_dirs = settings.auto_clean_work_dirs
  policyDraft.work_dir_kept_days = settings.work_dir_kept_days
  policyDraft.auto_clean_worktrees = settings.auto_clean_worktrees
  policyDraft.worktree_kept_days = settings.worktree_kept_days
}

function mergePolicyDraft(previous: StorageSettingsValues, next: StorageSettingsValues) {
  if (policyDraft.auto_clean_work_dirs === previous.auto_clean_work_dirs) {
    policyDraft.auto_clean_work_dirs = next.auto_clean_work_dirs
  }
  if (policyDraft.work_dir_kept_days === previous.work_dir_kept_days) {
    policyDraft.work_dir_kept_days = next.work_dir_kept_days
  }
  if (policyDraft.auto_clean_worktrees === previous.auto_clean_worktrees) {
    policyDraft.auto_clean_worktrees = next.auto_clean_worktrees
  }
  if (policyDraft.worktree_kept_days === previous.worktree_kept_days) {
    policyDraft.worktree_kept_days = next.worktree_kept_days
  }
}

const policyDirty = computed(() => {
  const current = overview.value?.settings
  if (!current) return false
  return (
    policyDraft.auto_clean_work_dirs !== current.auto_clean_work_dirs ||
    policyDraft.work_dir_kept_days !== current.work_dir_kept_days ||
    policyDraft.auto_clean_worktrees !== current.auto_clean_worktrees ||
    policyDraft.worktree_kept_days !== current.worktree_kept_days
  )
})

const policyIsDefault = computed(() => {
  const defs = overview.value?.settings.defaults
  if (!defs) return true
  return (
    policyDraft.auto_clean_work_dirs === defs.auto_clean_work_dirs &&
    policyDraft.work_dir_kept_days === defs.work_dir_kept_days &&
    policyDraft.auto_clean_worktrees === defs.auto_clean_worktrees &&
    policyDraft.worktree_kept_days === defs.worktree_kept_days
  )
})

let storageLoadSeq = 0
let hasLoadedPolicy = false

async function savePolicy() {
  const current = overview.value?.settings
  if (!current || savingPolicy.value || !policyDirty.value) return
  const changes: Partial<StorageSettingsValues> = {}
  if (policyDraft.auto_clean_work_dirs !== current.auto_clean_work_dirs) changes.auto_clean_work_dirs = policyDraft.auto_clean_work_dirs
  if (policyDraft.work_dir_kept_days !== current.work_dir_kept_days) changes.work_dir_kept_days = Math.round(policyDraft.work_dir_kept_days)
  if (policyDraft.auto_clean_worktrees !== current.auto_clean_worktrees) changes.auto_clean_worktrees = policyDraft.auto_clean_worktrees
  if (policyDraft.worktree_kept_days !== current.worktree_kept_days) changes.worktree_kept_days = Math.round(policyDraft.worktree_kept_days)
  savingPolicy.value = true
  policyNote.value = ''
  error.value = ''
  try {
    const res = await setStorageSettings(changes)
    // Invalidate any earlier in-flight load before applying saved settings.
    storageLoadSeq += 1
    if (overview.value && res?.settings) {
      overview.value = { ...overview.value, settings: res.settings }
      syncPolicyDraft(res.settings)
      hasLoadedPolicy = true
    }
    policyNote.value = w('storage.list.policy.saved')
    await load({ preserveBanner: true, forceSyncPolicy: true })
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    savingPolicy.value = false
  }
}

async function resetPolicy() {
  const defs = overview.value?.settings.defaults
  if (!defs || savingPolicy.value) return
  syncPolicyDraft(defs)
  if (policyDirty.value) {
    await savePolicy()
  }
}

// -- Loading & fallback ------------------------------------------------------

interface LoadOptions {
  preserveBanner?: boolean
  preserveError?: boolean
  forceSyncPolicy?: boolean
}

async function load(options: boolean | LoadOptions = false) {
  const opts: LoadOptions = typeof options === 'boolean' ? { preserveBanner: options } : options
  const mySeq = ++storageLoadSeq
  loading.value = true
  if (!opts.preserveBanner) banner.value = null
  try {
    const data = await getStorage()
    if (mySeq !== storageLoadSeq) return
    if (data && Array.isArray(data.places)) {
      const prevSettings = overview.value?.settings
      overview.value = data
      places.value = data.places
      announceDiskSpaceChanged()
      if (opts.forceSyncPolicy || !hasLoadedPolicy || !prevSettings) {
        syncPolicyDraft(data.settings)
        hasLoadedPolicy = true
      } else {
        mergePolicyDraft(prevSettings, data.settings)
      }
      const validWt = new Set(data.worktrees.filter(w => w.can_clean).map(w => w.id))
      selectedWorktrees.value = selectedWorktrees.value.filter(id => validWt.has(id))
      const validWd = new Set(data.work_dirs.filter(d => d.can_clean).map(d => d.id))
      selectedWorkDirs.value = selectedWorkDirs.value.filter(id => validWd.has(id))
      if (!hasPickedInitialTab.value) {
        hasPickedInitialTab.value = true
        if (data.worktrees.length === 0 && data.work_dirs.length > 0) section.value = 'work_dirs'
      }
      if (!opts.preserveError) error.value = ''
      return
    }
    // Older backend or partial mock: fall back to /console/places.
    const fallback = (await getPlaces()).places
    if (mySeq !== storageLoadSeq) return
    places.value = fallback
    overview.value = null
    if (!opts.preserveError) error.value = ''
  } catch (failure) {
    if (mySeq !== storageLoadSeq) return
    const status = (failure as { response?: { status?: number } })?.response?.status
    if (status === 404) {
      try {
        const fallback = (await getPlaces()).places
        if (mySeq !== storageLoadSeq) return
        places.value = fallback
        overview.value = null
        if (!opts.preserveError) error.value = ''
        return
      } catch (fallbackErr) {
        if (mySeq === storageLoadSeq && !opts.preserveError) error.value = describeConsoleError(fallbackErr, t, te)
        return
      }
    }
    if (!opts.preserveError) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mySeq === storageLoadSeq) loading.value = false
  }
}

function reloadFresh() {
  policyNote.value = ''
  void load(false)
}

// -- Open & merge actions ----------------------------------------------------

async function openHostPlace(key: string) {
  opening.value = `place:${key}`
  try {
    await openPlace(key)
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    opening.value = ''
  }
}

async function openItem(kind: StorageOpenKind, id: string) {
  opening.value = `${kind}:${id}`
  try {
    await openStorageItem(kind, id)
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    opening.value = ''
  }
}

function describeLanding(result: Landing, state: string): { type: 'success' | 'warning'; text: string } {
  if (result.status === 'landed' || result.status === 'unchanged') {
    const parts = [
      result.status === 'landed'
        ? t('power.trees.landed', { count: result.files.length + result.more })
        : t('power.trees.unchanged'),
    ]
    if (result.outside?.length) parts.push(t('power.trees.outsideNote', { files: result.outside.join(', ') }))
    if (result.skipped?.length) parts.push(t('power.trees.skippedNote', { files: result.skipped.join(', ') }))
    return { type: result.skipped?.length ? 'warning' : 'success', text: parts.join(' ') }
  }
  if (result.status === 'conflict') {
    if (result.resolving) return { type: 'warning', text: t('power.trees.resolving') }
    return { type: 'warning', text: state === 'kept' ? t('power.trees.keptClashes') : t('power.trees.stillClashes') }
  }
  const keptPaths = Array.isArray(result.kept_copies) ? result.kept_copies.join(', ') : (result.kept_copies ?? '')
  const kept = keptPaths ? ` ${t('power.trees.keptCopies', { paths: keptPaths })}` : ''
  return { type: 'warning', text: `${t('power.trees.failed', { detail: result.detail || '—' })}${kept}` }
}

async function mergeWorktree(item: StorageWorktree) {
  if (landingId.value || cleaning.value) return
  landingId.value = item.id
  error.value = ''
  try {
    const result = await landWorktree(item.id)
    banner.value = describeLanding(result, item.state)
    await load(true)
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    landingId.value = ''
  }
}

// -- Destructive cleanup confirmation & execution ---------------------------

function askCleanWorktrees(items: StorageWorktree[]) {
  const targets = items.filter(w => w.can_clean)
  if (!targets.length) return
  const totalBytes = targets.reduce((acc, w) => acc + (w.bytes || 0), 0)
  const warnings: string[] = []
  if (targets.some(w => w.state === 'held' || w.state === 'unlanded' || w.state === 'kept')) {
    warnings.push(w('storage.list.confirm.worktreesUnmergedWarn'))
  }
  const skippedFiles = targets.filter(w => w.reason === 'skipped' && w.conflicts.length).flatMap(w => w.conflicts)
  if (skippedFiles.length) {
    warnings.push(t('power.trees.discardSkipped', { files: skippedFiles.slice(0, 5).join(', ') }))
  }
  pending.value = {
    title: w('storage.list.confirm.worktreesTitle', { count: targets.length }),
    description: w('storage.list.confirm.worktreesText', {
      count: targets.length,
      size: formatBytes(totalBytes),
    }),
    warnings,
    items: targets.map(w => ({
      id: w.id,
      label: worktreeTitle(w),
      path: w.workdir || w.path,
      size: w.exists ? formatMaybeBound(w.bytes, w.bytes_whole) : t('power.runtime.places.missing'),
    })),
    wtIds: targets.map(w => w.id),
    wdIds: [],
    transcriptMode: null,
  }
  confirmOpen.value = true
}

function askCleanWorkDirs(items: StorageWorkDir[]) {
  const targets = items.filter(d => d.can_clean)
  if (!targets.length) return
  const totalBytes = targets.reduce((acc, d) => acc + (d.bytes || 0), 0)
  const warnings: string[] = []
  if (targets.some(d => d.scope === 'project' || d.referenced_by_project)) {
    warnings.push(w('storage.list.confirm.projectWorkDirWarn'))
  }
  pending.value = {
    title: w('storage.list.confirm.workDirsTitle', { count: targets.length }),
    description: w('storage.list.confirm.workDirsText', {
      count: targets.length,
      size: formatBytes(totalBytes),
    }),
    warnings,
    items: targets.map(d => ({
      id: d.id,
      label: workDirTitle(d),
      path: d.path,
      size: formatMaybeBound(d.bytes, d.bytes_whole),
    })),
    wtIds: [],
    wdIds: targets.map(d => d.id),
    transcriptMode: null,
  }
  confirmOpen.value = true
}

function askCleanTranscripts(mode: 'expired' | 'outputs') {
  const tr = overview.value?.transcripts
  if (!tr) return
  const count = mode === 'expired' ? tr.expired_count : tr.outputs_count
  const bytes = mode === 'expired' ? tr.expired_bytes : tr.outputs_bytes
  if (count === 0) return
  pending.value = {
    title: w(mode === 'expired'
      ? 'storage.list.confirm.expiredTitle'
      : 'storage.list.confirm.outputsTitle'),
    description: w(mode === 'expired'
      ? 'storage.list.confirm.expiredText'
      : 'storage.list.confirm.outputsText', { count, size: formatBytes(bytes) }),
    warnings: [],
    items: [],
    wtIds: [],
    wdIds: [],
    transcriptMode: mode,
  }
  confirmOpen.value = true
}

function askCleanHanded() {
  const handed = overview.value?.handed
  if (!handed?.count) return
  pending.value = {
    title: w('storage.list.confirm.handedTitle'),
    description: w('storage.list.confirm.handedText', {
      count: handed.count,
      size: formatBytes(handed.bytes),
    }),
    warnings: [w('storage.list.confirm.handedWarn')],
    items: handed.files.map(file => ({ id: `handed:${file.id}`, label: file.name, size: formatBytes(file.bytes) })),
    wtIds: [],
    wdIds: [],
    transcriptMode: 'handed',
    handed: { upto: handed.upto, ids: handed.files.map(file => file.id) },
  }
  confirmOpen.value = true
}

function askCleanAllStale() {
  const s = staleSummary.value
  if (s.totalCount === 0) return
  const warnings: string[] = []
  if (staleWorktrees.value.some(w => w.state === 'held' || w.state === 'unlanded' || w.state === 'kept')) {
    warnings.push(w('storage.list.confirm.worktreesUnmergedWarn'))
  }
  const preview = [
    ...staleWorktrees.value.map(tree => ({
      id: `wt:${tree.id}`,
      label: `${w('storage.list.tabs.worktrees')} · ${worktreeTitle(tree)}`,
      path: tree.workdir || tree.path,
      size: formatMaybeBound(tree.bytes, tree.bytes_whole),
    })),
    ...staleWorkDirs.value.map(d => ({
      id: `wd:${d.id}`,
      label: `${w('storage.list.tabs.workDirs')} · ${workDirTitle(d)}`,
      path: d.path,
      size: formatMaybeBound(d.bytes, d.bytes_whole),
    })),
  ]
  if (s.expiredTranscripts > 0) {
    preview.push({
      id: 'tr:expired',
      label: w('storage.list.transcripts.expiredSummaryItem', { count: s.expiredTranscripts }),
      path: '',
      size: formatBytes(overview.value?.transcripts.expired_bytes ?? 0),
    })
  }
  const wtBytes = staleWorktrees.value.reduce((acc, w) => acc + (w.bytes || 0), 0)
  const wdBytes = staleWorkDirs.value.reduce((acc, d) => acc + (d.bytes || 0), 0)
  const trBytes = overview.value?.transcripts.expired_bytes ?? 0
  pending.value = {
    title: w('storage.list.confirm.staleAllTitle'),
    description: w('storage.list.confirm.staleAllText', {
      worktrees: s.wtIds.length,
      workDirs: s.wdIds.length,
      transcripts: s.expiredTranscripts,
      size: formatBytes(s.bytes),
    }),
    warnings,
    items: preview,
    wtIds: s.wtIds,
    wdIds: s.wdIds,
    transcriptMode: s.expiredTranscripts > 0 ? 'expired' : null,
    wtBytes,
    wdBytes,
    trBytes,
    trCount: s.expiredTranscripts,
  }
  confirmOpen.value = true
}

async function runConfirmedClean() {
  const job = pending.value
  if (!job || cleaning.value) return
  cleaning.value = true
  error.value = ''
  let cleanedCount = 0
  let deferredCount = 0
  let failedCount = 0
  let newerCount = 0
  let freedBytes = 0
  let wtDone = false
  let wdDone = false
  let trDone = false

  const buildSummaryText = () => {
    const parts: string[] = [
      w('storage.list.result.cleaned', { count: cleanedCount, size: formatBytes(freedBytes) }),
    ]
    if (deferredCount > 0) {
      parts.push(w('storage.list.result.deferred', { count: deferredCount }))
    }
    if (failedCount > 0) {
      parts.push(w('storage.list.result.failed', { count: failedCount }))
    }
    if (newerCount > 0) {
      parts.push(w('storage.list.result.newer', { count: newerCount }))
    }
    return parts.join(' ')
  }

  try {
    if (job.wtIds.length) {
      const res = await cleanWorktrees(job.wtIds)
      wtDone = true
      cleanedCount += res.cleaned.length
      deferredCount += res.deferred.length
      failedCount += res.failed.length
      freedBytes += res.freed_bytes
    }
    if (job.wdIds.length) {
      const res = await cleanWorkDirs(job.wdIds)
      wdDone = true
      cleanedCount += res.cleaned.length
      failedCount += res.failed.length
      freedBytes += res.freed_bytes
    }
    if (job.transcriptMode) {
      const res = await (job.handed ? cleanTranscripts('handed', job.handed) : cleanTranscripts(job.transcriptMode))
      trDone = true
      cleanedCount += res.cleaned
      failedCount += res.skipped
      freedBytes += res.freed_bytes
      newerCount += res.newer ?? 0
    }
    banner.value = {
      type: deferredCount > 0 || failedCount > 0 ? 'warning' : 'success',
      text: buildSummaryText(),
    }
    confirmOpen.value = false
    pending.value = null
    await load(true)
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
    if (wtDone || wdDone || trDone) {
      banner.value = {
        type: 'warning',
        text: buildSummaryText(),
      }
      const remainingWt = wtDone ? [] : job.wtIds
      const remainingWd = wdDone ? [] : job.wdIds
      const remainingTr = trDone ? null : job.transcriptMode
      const remainingItems = job.items.filter(entry => {
        if (wtDone && entry.id.startsWith('wt:')) return false
        if (wdDone && entry.id.startsWith('wd:')) return false
        if (trDone && entry.id === 'tr:expired') return false
        return true
      })
      if (remainingWt.length || remainingWd.length || remainingTr) {
        const remainingTrCount = remainingTr ? (job.trCount ?? 0) : 0
        const remainingBytes = (remainingWt.length ? (job.wtBytes ?? 0) : 0)
          + (remainingWd.length ? (job.wdBytes ?? 0) : 0)
          + (remainingTr ? (job.trBytes ?? 0) : 0)
        const unmergedWarn = w('storage.list.confirm.worktreesUnmergedWarn')
        const remainingWarnings = wtDone ? job.warnings.filter(w => w !== unmergedWarn) : job.warnings
        const remainingDescription = (job.wtBytes !== undefined || job.wdBytes !== undefined || job.trBytes !== undefined)
          ? w('storage.list.confirm.staleAllText', {
              worktrees: remainingWt.length,
              workDirs: remainingWd.length,
              transcripts: remainingTrCount,
              size: formatBytes(remainingBytes),
            })
          : job.description
        pending.value = {
          ...job,
          description: remainingDescription,
          warnings: remainingWarnings,
          items: remainingItems,
          wtIds: remainingWt,
          wdIds: remainingWd,
          transcriptMode: remainingTr,
          wtBytes: wtDone ? 0 : job.wtBytes,
          wdBytes: wdDone ? 0 : job.wdBytes,
          trBytes: trDone ? 0 : job.trBytes,
          trCount: trDone ? 0 : job.trCount,
        }
      } else {
        confirmOpen.value = false
        pending.value = null
      }
      try {
        await load({ preserveBanner: true, preserveError: true })
      } catch {
        // Keep the primary cleanup error visible if the refresh also fails.
      }
    }
  } finally {
    cleaning.value = false
  }
}

// Adding up the sizes takes the host seconds: not before somebody gets here.
useWhenSeen(() => card.value?.$el ?? null, () => void load())
defineExpose({ load })
</script>

<style scoped>
.block { margin: 8px 0; }
.say { margin: 0 0 var(--nk-s-2); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.unit { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.days { width: 68px; }
.end { display: flex; flex-wrap: wrap; align-items: center; gap: var(--nk-s-2); padding-top: var(--nk-s-2); }
.end .el-button + .el-button { margin: 0; }
.end .say { margin: 0; }

/* What it takes up: three figures and one button. */
.overview { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-6); padding: var(--nk-s-2) 0 var(--nk-s-5); }
.figures { flex: 1 1 320px; display: flex; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-8); margin: 0; }
.figure dt { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.figure dd { margin: 2px 0 0; color: var(--nk-ink); font: 500 var(--nk-fs-xl) / 1.2 var(--nk-font-num); font-variant-numeric: tabular-nums; white-space: nowrap; }
.figure--warn dd { color: var(--nk-warn); }

.breakdown { padding-bottom: var(--nk-s-3); }
.bar-track { display: flex; gap: 2px; height: 8px; border-radius: var(--nk-r-pill); overflow: hidden; background: var(--nk-surface-sunken); }
.bar-segment { height: 100%; min-width: 4px; }
.legend { display: flex; flex-wrap: wrap; gap: 4px var(--nk-s-4); margin-top: 10px; }
.legend-item { display: inline-flex; align-items: center; gap: 6px; padding: 2px 0; border: 0; background: none; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); border-radius: var(--nk-r-mark); }
.legend-item.is-clickable { cursor: pointer; }
.legend-item.is-clickable:hover { color: var(--nk-hover-ink, var(--nk-primary-ink)); }
.legend-item.is-clickable:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.legend-size { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }

.lists-tabs { margin-bottom: var(--nk-s-3); }
.lists { position: relative; }
.toolbar, .bulk-bar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-3); margin-bottom: var(--nk-s-2); }
.filter-group, .bulk-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.bulk-actions .el-button + .el-button { margin: 0; }
.filter-chip { display: inline-flex; align-items: center; gap: 5px; padding: 4px 10px; border: 0; border-radius: var(--nk-r-pill); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); transition: background-color var(--nk-t-base), color var(--nk-t-base); }
.filter-chip:hover { color: var(--nk-ink); background: var(--nk-primary-soft); }
.filter-chip.is-active { background: var(--nk-primary-soft); color: var(--nk-primary-ink); font-weight: 500; }
.filter-chip:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.chip-count { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; opacity: .75; }
.sort-select { width: 168px; }

/* Rows divided by thin lines, not a box each. */
.item-row { display: flex; align-items: flex-start; gap: var(--nk-s-3); padding: 12px 0; border-top: 1px solid var(--nk-line); }
.item-check { margin-top: -2px; }
.item-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.item-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.item-title { color: var(--nk-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.item-meta { display: flex; flex-wrap: wrap; gap: 2px 10px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.meta-warn { color: var(--nk-warn); }
.item-path, .path { color: var(--nk-ink-2); font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); letter-spacing: 0; overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.item-aside { display: flex; flex-direction: column; align-items: flex-end; gap: 8px; flex-shrink: 0; }
.item-size { font: var(--nk-type-value); font-variant-numeric: tabular-nums; white-space: nowrap; }
.item-actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 6px; }
.item-actions .el-button + .el-button { margin-left: 0; }
.in-use-label { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.empty-state { padding: var(--nk-s-4) 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); border-top: 1px solid var(--nk-line); }
/* Of no tab: apart from the list above it, and not the last row of it. */
.handed { margin-top: var(--nk-s-4); border-top: 1px solid var(--nk-line); }
.size { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }

/* Confirm dialog */
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; margin: 4px 0 0; }
.confirm-desc { margin: 0 0 10px; font-size: var(--nk-fs-sm); line-height: 1.6; }
.confirm-warn { margin: 0 0 10px; padding: 8px 12px; border-radius: var(--nk-r-row); background: var(--nk-card); border: 1px solid var(--nk-card-edge); border-left: 3px solid var(--nk-warn); color: var(--nk-warn); font-size: var(--nk-fs-sm); line-height: 1.5; }
.confirm-list { margin: 8px 0; padding: 0; list-style: none; max-height: 220px; overflow-y: auto; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-row); }
.confirm-list li { padding: 8px 10px; border-top: 1px solid var(--nk-card-edge); }
.confirm-list li:first-child { border-top: 0; }
.confirm-list__row { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: var(--nk-fs-sm); }
/* Names alone, a line each. Seven and a half are seen at once: the half one says that there are more. */
.confirm-list--names { max-height: 240px; }
/* (With room at the end for the bar it scrolls by.) */
.confirm-list--names li { padding: 5px 20px 5px 10px; }
/* One line, whatever it is called: what does not fit scrolls by under the pointer (static/neko-ui.js). */
.confirm-list__name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.confirm-list__size { flex: none; color: var(--nk-ink-2); font-variant-numeric: tabular-nums; }
.confirm-list__path { font-family: var(--nk-font-mono); letter-spacing: 0; font-size: var(--nk-fs-xs); color: var(--nk-ink-2); overflow-wrap: anywhere; margin-top: 2px; -webkit-user-select: text; user-select: text; }

@media (max-width: 760px) {
  .item-row { flex-wrap: wrap; }
  .item-aside { width: 100%; flex-direction: row; align-items: center; justify-content: space-between; }
}
</style>
