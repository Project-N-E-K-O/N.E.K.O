<template>
  <!-- Plugins · Runtime & tenants: one sheet inside NavPage, dual perspective via .nk-seg
       ("Runtime & pools" for users, "Developer diagnostics" for plugin authors). -->
  <div class="rt-page" data-testid="runtime-scheduler-page">
    <NavPage :items="navItems" :label="w('nav')" :frozen="leaving">
      <template #head>
        <div class="rt-bar">
          <div class="rt-bar__left">
            <p class="rt-lead">{{ w('subtitle') }}</p>
            <div class="nk-seg rt-seg" role="tablist" :aria-label="w('title')" data-testid="runtime-view-switch">
              <button
                id="rt-tab-user"
                ref="userTabRef"
                type="button"
                role="tab"
                class="nk-seg__item"
                :class="{ 'is-active': activeView === 'user' }"
                :aria-selected="activeView === 'user'"
                aria-controls="rt-panel-user"
                :tabindex="activeView === 'user' ? 0 : -1"
                data-view="user"
                @click="setView('user')"
                @keydown="onViewTabKeydown($event, 'user')"
              >
                <span>{{ w('views.user') }}</span>
                <span v-if="userActiveCount > 0" class="rt-pill">{{ userActiveCount }}</span>
              </button>
              <button
                id="rt-tab-developer"
                ref="devTabRef"
                type="button"
                role="tab"
                class="nk-seg__item"
                :class="{ 'is-active': activeView === 'developer' }"
                :aria-selected="activeView === 'developer'"
                aria-controls="rt-panel-developer"
                :tabindex="activeView === 'developer' ? 0 : -1"
                data-view="developer"
                @click="setView('developer')"
                @keydown="onViewTabKeydown($event, 'developer')"
              >
                <span>{{ w('views.developer') }}</span>
                <span v-if="devActiveCount > 0" class="rt-pill">{{ devActiveCount }}</span>
              </button>
            </div>
          </div>

          <div class="rt-bar__actions">
            <el-button
              v-if="activeView === 'user'"
              type="primary"
              size="small"
              :disabled="busyKey !== null"
              data-testid="open-create-pool"
              @click="openCreatePoolDialog"
            >{{ w('controls.createPool') }}</el-button>
            <el-button
              size="small"
              :loading="loading"
              :disabled="busyKey !== null"
              data-testid="runtime-refresh"
              @click="loadAll(true)"
            >{{ w('refresh') }}</el-button>
          </div>
        </div>

        <dl v-if="overview" class="rt-kpis" data-testid="runtime-kpis">
          <div class="rt-kpi">
            <dt class="rt-kpi__label">{{ w('kpi.processes') }}</dt>
            <dd class="rt-kpi__val">{{ processCount }}</dd>
          </div>
          <div class="rt-kpi">
            <dt class="rt-kpi__label">{{ w('kpi.memoryUss') }}</dt>
            <dd class="rt-kpi__val">{{ formattedMemory }}</dd>
          </div>
          <div class="rt-kpi">
            <dt class="rt-kpi__label">{{ w('kpi.standbyReady') }}</dt>
            <dd class="rt-kpi__val">{{ standbyPlugins.length }}</dd>
          </div>
          <div class="rt-kpi">
            <dt class="rt-kpi__label">{{ w('kpi.advisories') }}</dt>
            <dd class="rt-kpi__val">{{ activeAdvisoryTotal }}</dd>
          </div>
          <div v-if="estimatedSavingsMb > 0" class="rt-kpi rt-kpi--accent">
            <dt class="rt-kpi__label">{{ w('kpi.estimatedSavings') }}</dt>
            <dd class="rt-kpi__val">~{{ estimatedSavingsMb }} MB</dd>
          </div>
        </dl>
      </template>

      <div v-if="loading && !overview" class="rt-state" data-testid="runtime-loading">
        {{ w('loading') }}
      </div>
      <div v-else-if="!overview" class="rt-state" data-testid="runtime-load-failed">
        <span>{{ w('loadFailed') }}</span>
        <el-button size="small" @click="loadAll(true)">{{ w('retry') }}</el-button>
      </div>

      <!-- View 1: User runtime, shared pools, topology & placement -->
      <div
        v-else-if="activeView === 'user'"
        id="rt-panel-user"
        role="tabpanel"
        aria-labelledby="rt-tab-user"
        class="nk-card rt-paper"
        data-testid="runtime-user-view"
      >
        <!-- Suggestions -->
        <section id="rt-advisories" class="rt-section" data-testid="section-user-advisories">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.advisories') }}</h2>
            <button
              v-if="dismissedUserCount > 0 || showDismissed"
              type="button"
              class="rt-link"
              data-testid="toggle-dismissed"
              @click="toggleShowDismissed"
            >{{ showDismissed ? w('controls.hideDismissed') : w('controls.showDismissed') }}</button>
          </header>

          <div v-if="advisoriesLoadFailed" class="rt-adv-error" data-testid="user-advisories-error">
            <span>{{ w('advisory.loadFailed') }}</span>
            <el-button
              size="small"
              :loading="advisoriesLoading"
              data-testid="user-advisories-retry"
              @click="retryAdvisories"
            >{{ w('retry') }}</el-button>
          </div>
          <p v-if="!advisoriesLoadFailed && userAdvisories.length === 0" class="rt-muted" data-testid="user-advisories-empty">
            {{ w('advisory.empty') }}
          </p>
          <ul v-else-if="userAdvisories.length > 0" class="rt-adv-list">
            <li
              v-for="item in userAdvisories"
              :key="item.id"
              class="rt-adv"
              :class="{ 'rt-adv--dismissed': item.dismissed }"
              :data-advisory-id="item.id"
              data-testid="user-advisory-item"
            >
              <i class="rt-dot" :class="`rt-dot--${item.severity}`" aria-hidden="true" />
              <div class="rt-adv__main">
                <p class="rt-adv__title">
                  <span>{{ advisoryText(item, 'title') }}</span>
                  <span v-if="item.estimated_savings_mb" class="rt-chip rt-chip--accent">
                    {{ w('advisory.savings', { mb: item.estimated_savings_mb }) }}
                  </span>
                </p>
                <p class="rt-adv__desc">{{ advisoryText(item, 'desc') }}</p>
              </div>
              <div class="rt-adv__actions">
                <el-button
                  v-for="(action, idx) in item.actions"
                  :key="action.action_id"
                  size="small"
                  :type="idx === 0 && action.kind === 'apply' ? 'primary' : undefined"
                  :loading="busyKey === `${item.id}:${action.action_id}`"
                  :disabled="busyKey !== null"
                  :data-action="action.action_id"
                  @click="runUserAdvisoryAction(item, action)"
                >{{ advisoryActionLabel(action.action_id) }}</el-button>
                <el-button
                  v-if="item.dismissible && !item.dismissed"
                  size="small"
                  text
                  :disabled="busyKey !== null"
                  data-testid="user-advisory-dismiss"
                  @click="dismissOne(item.id)"
                >{{ w('advisory.dismiss') }}</el-button>
                <el-button
                  v-else-if="item.dismissed"
                  size="small"
                  text
                  :disabled="busyKey !== null"
                  data-testid="user-advisory-restore"
                  @click="restoreOne(item.id)"
                >{{ w('advisory.restore') }}</el-button>
              </div>
            </li>
          </ul>
        </section>

        <!-- Shared pools topology -->
        <section id="rt-pools" class="rt-section" data-testid="section-pools">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.pools') }}</h2>
            <span class="rt-muted">
              {{ w('standbyShell.title') }} ·
              {{ standbyShellCount > 0 ? w('standbyShell.ready', { count: standbyShellCount }) : w('standbyShell.empty') }}
              <template v-if="standbyShellClaims > 0">
                · {{ w('standbyShell.claims', { count: standbyShellClaims }) }}
              </template>
            </span>
          </header>

          <div class="rt-pool-list">
            <div
              v-for="pool in overview.pools"
              :key="pool.pool_id"
              class="rt-pool-row"
              :data-pool-id="pool.pool_id"
              data-testid="pool-row"
            >
              <div class="rt-pool-row__top">
                <div class="rt-pool-row__id">
                  <StateDot :kind="pool.alive ? 'on' : 'off'" :text="pool.alive ? w('pool.running') : w('pool.idle')" />
                  <code class="rt-mono rt-pool-row__name">{{ pool.pool_id }}</code>
                  <span class="rt-chip">{{ pool.builtin ? w('pool.builtin') : w('pool.custom') }}</span>
                  <span v-if="pool.pid" class="rt-muted rt-mono">{{ w('pool.pid', { pid: pool.pid }) }}</span>
                </div>
                <div class="rt-pool-row__metrics">
                  <span>{{ w('pool.members', { count: pool.plugin_count, max: pool.max_plugins }) }}</span>
                  <span v-if="poolMemoryMb(pool) !== null">{{ w('pool.memory', { mb: poolMemoryMb(pool) }) }}</span>
                  <span v-if="pool.alive">{{ w('pool.lag', { ms: Math.round(pool.event_loop_lag_ms_p95) }) }}</span>
                  <span>{{ w('pool.sensitivity', { level: w(`pool.sensitivities.${pool.watchdog_sensitivity}`) }) }}</span>
                  <el-button
                    v-if="!pool.builtin"
                    size="small"
                    type="danger"
                    plain
                    :disabled="busyKey !== null"
                    data-testid="delete-pool-btn"
                    @click="confirmDeletePool(pool)"
                  >{{ w('pool.delete') }}</el-button>
                </div>
              </div>
              <p v-if="pool.description" class="rt-pool-row__desc">{{ pool.description }}</p>
              <div v-if="pool.plugin_ids.length > 0" class="rt-members">
                <router-link
                  v-for="pid in pool.plugin_ids"
                  :key="pid"
                  class="rt-member-chip"
                  :to="`/plugins/${encodeURIComponent(pid)}`"
                >{{ pluginNameOf(pid) }}</router-link>
              </div>
              <p v-else class="rt-muted">{{ w('pool.empty') }}</p>
            </div>

            <div
              v-for="item in drainingPools"
              :key="`draining-${item.pool_id}`"
              class="rt-pool-row rt-pool-row--draining"
              :data-pool-id="item.pool_id"
              data-testid="draining-pool-row"
            >
              <div class="rt-pool-row__top">
                <div class="rt-pool-row__id">
                  <StateDot kind="off" :text="w('pool.draining')" />
                  <code class="rt-mono rt-pool-row__name">{{ item.pool_id }}</code>
                  <span class="rt-chip rt-chip--warn">{{ w('pool.pendingDrainBadge') }}</span>
                  <span v-if="item.pid" class="rt-muted rt-mono">{{ w('pool.pid', { pid: item.pid }) }}</span>
                </div>
                <div class="rt-pool-row__metrics">
                  <el-button
                    size="small"
                    type="warning"
                    plain
                    :loading="busyKey === `pool:del:${item.pool_id}`"
                    :disabled="busyKey !== null"
                    data-testid="retry-drain-pool-btn"
                    @click="retryDrainPool(item.pool_id)"
                  >{{ w('pool.retryDrain') }}</el-button>
                </div>
              </div>
              <p v-if="formatFailedMigrations(item.failed_migrations)" class="rt-pool-row__desc">
                {{ w('pool.failedMigrations', { detail: formatFailedMigrations(item.failed_migrations) }) }}
              </p>
              <div v-if="item.remaining_plugins.length > 0" class="rt-members">
                <router-link
                  v-for="pid in item.remaining_plugins"
                  :key="pid"
                  class="rt-member-chip"
                  :to="`/plugins/${encodeURIComponent(pid)}`"
                >{{ pluginNameOf(pid) }}</router-link>
              </div>
            </div>
          </div>
        </section>

        <!-- Dedicated & standby processes -->
        <section id="rt-processes" class="rt-section" data-testid="section-processes">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.processes') }}</h2>
          </header>

          <div v-if="dedicatedProcesses.length > 0" class="rt-proc-list">
            <div v-for="proc in dedicatedProcesses" :key="proc.pid" class="rt-proc-row">
              <div class="rt-proc-row__main">
                <StateDot kind="on" :text="proc.plugin_ids.map(pluginNameOf).join(', ')" />
                <code class="rt-mono rt-muted">{{ w('pool.pid', { pid: proc.pid }) }}</code>
              </div>
              <div class="rt-proc-row__stats">
                <span>{{ w('pool.memory', { mb: round1(proc.memory_uss_mb ?? proc.memory_mb) }) }}</span>
                <span>{{ w('dev.threads', { count: proc.num_threads }) }}</span>
              </div>
            </div>
          </div>

          <div v-if="standbyPlugins.length > 0" class="rt-standby-strip" data-testid="standby-plugins-list">
            <span class="rt-muted">{{ w('kpi.standbyReady') }}:</span>
            <router-link
              v-for="row in standbyPlugins"
              :key="row.plugin_id"
              class="rt-member-chip"
              :to="`/plugins/${encodeURIComponent(row.plugin_id)}`"
            >
              <StateDot kind="standby" :text="row.name || row.plugin_id" />
            </router-link>
          </div>
          <p v-if="dedicatedProcesses.length === 0 && standbyPlugins.length === 0" class="rt-muted">
            {{ w('pool.empty') }}
          </p>
        </section>

        <!-- Plugin placement & activation orchestration -->
        <section id="rt-assignments" class="rt-section" data-testid="section-assignments">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.assignments') }}</h2>
          </header>

          <div class="rt-assign-list">
            <div
              v-for="row in overview.plugins"
              :key="row.plugin_id"
              class="rt-assign-row"
              :data-plugin-id="row.plugin_id"
              data-testid="assignment-row"
            >
              <div class="rt-assign-row__info">
                <div class="rt-assign-row__title">
                  <router-link class="rt-link-plain" :to="`/plugins/${encodeURIComponent(row.plugin_id)}`">
                    {{ row.name || row.plugin_id }}
                  </router-link>
                  <code class="rt-mono rt-muted">{{ row.plugin_id }}</code>
                  <span v-if="demotionOf(row)" class="rt-chip rt-chip--warn" data-testid="demoted-badge">
                    {{ w('assignment.demotedBadge') }}
                  </span>
                  <span
                    v-if="isTrustRestrictedForShared(row)"
                    class="rt-chip rt-chip--warn"
                    data-testid="trust-restricted-badge"
                  >
                    {{ w('assignment.trustRestrictedBadge') }}
                  </span>
                  <span
                    v-else-if="draftFor(row).target_mode === 'shared' && isCrossTierPoolOverride(row, draftFor(row).pool_id)"
                    class="rt-chip rt-chip--warn"
                    data-testid="cross-tier-pool-badge"
                  >
                    {{ w('assignment.crossTierBadge') }}
                  </span>
                  <span v-if="row.user_override?.lock_assignment" class="rt-chip">
                    {{ w('assignment.lockedBadge') }}
                  </span>
                </div>
                <p class="rt-assign-row__meta">
                  <StateDot :kind="rowStateKind(row)" :text="rowStateText(row)" />
                  <span v-if="hardBlockedText(row)" class="rt-muted">
                    · {{ w('assignment.hardBlockedHint', { reasons: hardBlockedText(row) }) }}
                  </span>
                  <span v-else-if="isTrustRestrictedForShared(row)" class="rt-muted">
                    · {{
                      trustBlockedText(row)
                        ? w('assignment.trustBlockedHint', { reasons: trustBlockedText(row) })
                        : w('assignment.trustBlockedHintGeneric')
                    }}
                  </span>
                  <span
                    v-else-if="draftFor(row).target_mode === 'shared' && isCrossTierPoolOverride(row, draftFor(row).pool_id)"
                    class="rt-muted"
                    data-testid="cross-tier-pool-hint"
                  >
                    · {{
                      w('assignment.crossTierHint', {
                        defaultPool: row.eligibility?.default_pool_id || '',
                        pool: draftFor(row).pool_id || '',
                      })
                    }}
                  </span>
                </p>
              </div>

              <div class="rt-assign-row__controls">
                <el-select
                  v-model="draftFor(row).target_mode"
                  size="small"
                  class="rt-ctl-mode"
                  :disabled="busyKey !== null"
                  :aria-label="w('assignment.mode')"
                  data-testid="assign-mode-select"
                  @update:model-value="markDraftDirty(row.plugin_id)"
                >
                  <el-option value="auto" :label="w('assignment.modes.auto')" />
                  <el-option
                    value="shared"
                    :label="isTrustRestrictedForShared(row) ? w('assignment.modes.sharedOverride') : w('assignment.modes.shared')"
                    :disabled="!canShare(row)"
                  />
                  <el-option value="dedicated" :label="w('assignment.modes.dedicated')" />
                </el-select>

                <el-select
                  v-if="draftFor(row).target_mode === 'shared'"
                  v-model="draftFor(row).pool_id"
                  size="small"
                  class="rt-ctl-pool"
                  :disabled="busyKey !== null"
                  :aria-label="w('assignment.pool')"
                  data-testid="assign-pool-select"
                  @update:model-value="markDraftDirty(row.plugin_id)"
                >
                  <el-option
                    v-for="pool in overview.pools"
                    :key="pool.pool_id"
                    :value="pool.pool_id"
                    :label="isCrossTierPoolOverride(row, pool.pool_id) ? w('assignment.crossTierPoolOption', { pool: pool.pool_id }) : pool.pool_id"
                  />
                </el-select>

                <el-select
                  v-model="draftFor(row).activation_mode"
                  size="small"
                  class="rt-ctl-act"
                  :disabled="busyKey !== null"
                  :aria-label="w('assignment.activation')"
                  data-testid="assign-activation-select"
                  @update:model-value="markDraftDirty(row.plugin_id)"
                >
                  <el-option value="auto" :label="w('assignment.activations.auto')" />
                  <el-option value="always" :label="w('assignment.activations.always')" />
                  <el-option value="on_demand" :label="w('assignment.activations.on_demand')" />
                </el-select>

                <label class="rt-lock-check nk-check">
                  <input
                    v-model="draftFor(row).lock_assignment"
                    type="checkbox"
                    :disabled="busyKey !== null"
                    @change="markDraftDirty(row.plugin_id)"
                  />
                  <i class="nk-pawmark" aria-hidden="true" />
                  <span class="nk-capbox">{{ w('assignment.lock') }}</span>
                </label>

                <el-button
                  v-if="demotionOf(row)"
                  size="small"
                  :loading="busyKey === `clear:${row.plugin_id}`"
                  :disabled="busyKey !== null"
                  data-testid="clear-demotion-btn"
                  @click="clearDemotionFor(row)"
                >{{ w('assignment.clearDemotion') }}</el-button>

                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="busyKey === `assign:${row.plugin_id}`"
                  :disabled="busyKey !== null"
                  data-testid="save-assignment-btn"
                  @click="saveAssignmentFor(row)"
                >{{ w('assignment.apply') }}</el-button>
              </div>
            </div>
          </div>
        </section>

        <!-- Global runtime policy switches -->
        <section id="rt-settings" class="rt-section" data-testid="section-settings">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.settings') }}</h2>
          </header>

          <div class="rt-setting-row">
            <div class="rt-setting-row__main">
              <p class="rt-setting-row__title">{{ w('controls.sharedHost') }}</p>
              <p class="rt-setting-row__hint">{{ w('controls.sharedHostHint') }}</p>
            </div>
            <el-switch
              :model-value="overview.policy_shared_host_enabled"
              :loading="busyKey === 'settings:shared'"
              :disabled="busyKey !== null"
              :aria-label="w('controls.sharedHost')"
              data-testid="toggle-shared-host"
              @update:model-value="(val: string | number | boolean) => toggleSharedHost(Boolean(val))"
            />
          </div>

          <div class="rt-setting-row">
            <div class="rt-setting-row__main">
              <p class="rt-setting-row__title">{{ w('controls.faultReporting') }}</p>
              <p class="rt-setting-row__hint">{{ w('controls.faultReportingHint') }}</p>
            </div>
            <el-switch
              :model-value="overview.marketplace_fault_reporting_enabled"
              :loading="busyKey === 'settings:fault'"
              :disabled="busyKey !== null"
              :aria-label="w('controls.faultReporting')"
              data-testid="toggle-fault-reporting"
              @update:model-value="(val: string | number | boolean) => toggleFaultReporting(Boolean(val))"
            />
          </div>
        </section>
      </div>

      <!-- View 2: Developer diagnostics & advisories -->
      <div
        v-else
        id="rt-panel-developer"
        role="tabpanel"
        aria-labelledby="rt-tab-developer"
        class="nk-card rt-paper"
        data-testid="runtime-developer-view"
      >
        <section id="rt-dev-advisories" class="rt-section" data-testid="section-dev-advisories">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.devAdvisories') }}</h2>
            <div class="rt-dev-filters">
              <el-select
                v-model="selectedDevPlugin"
                size="small"
                class="rt-ctl-filter"
                :aria-label="w('controls.filterPlugin')"
                data-testid="dev-plugin-filter"
              >
                <el-option value="" :label="w('controls.allPlugins')" />
                <el-option
                  v-for="row in overview.plugins"
                  :key="row.plugin_id"
                  :value="row.plugin_id"
                  :label="`${row.name || row.plugin_id} (${row.plugin_id})`"
                />
              </el-select>
              <button
                v-if="dismissedDevCount > 0 || showDismissed"
                type="button"
                class="rt-link"
                @click="toggleShowDismissed"
              >{{ showDismissed ? w('controls.hideDismissed') : w('controls.showDismissed') }}</button>
            </div>
          </header>

          <div v-if="advisoriesLoadFailed" class="rt-adv-error" data-testid="dev-advisories-load-error">
            <span>{{ w('advisory.loadFailed') }}</span>
            <el-button
              size="small"
              :loading="advisoriesLoading"
              data-testid="dev-advisories-load-retry"
              @click="retryAdvisories"
            >{{ w('retry') }}</el-button>
          </div>

          <DeveloperAdvisoryList
            v-if="!advisoriesLoadFailed || filteredDevAdvisories.length > 0"
            :items="filteredDevAdvisories"
            :busy-id="busyAdvisoryId"
            @dismiss="dismissOne"
            @restore="restoreOne"
          />
        </section>

        <section id="rt-dev-matrix" class="rt-section" data-testid="section-dev-matrix">
          <header class="rt-section__head">
            <h2 class="rt-section__title">{{ w('sections.devMatrix') }}</h2>
          </header>

          <div class="rt-matrix">
            <FoldRow
              v-for="row in filteredDevPlugins"
              :key="row.plugin_id"
              :open="openedDevRows.has(row.plugin_id)"
              :head-test="`dev-row-${row.plugin_id}`"
              @update:open="(open: boolean) => setDevRowOpen(row.plugin_id, open)"
            >
              <template #title>
                <span>{{ row.name || row.plugin_id }}</span>
                <code class="rt-mono rt-muted">{{ row.plugin_id }}</code>
                <span
                  class="rt-chip"
                  :class="isAutoSharedEligible(row) ? 'rt-chip--accent' : 'rt-chip--warn'"
                >{{
                  !canShare(row)
                    ? w('dev.dedicatedOnly')
                    : isTrustRestrictedForShared(row)
                      ? w('dev.trustRestricted')
                      : w('dev.eligible')
                }}</span>
              </template>
              <template #hint>{{ devSummaryHint(row) }}</template>

              <div class="rt-dev-detail">
                <div class="rt-dev-metrics">
                  <span v-if="row.eligibility?.install_channel">
                    {{ w('dev.channel', { channel: row.eligibility.install_channel }) }}
                  </span>
                  <span v-if="row.startup_ms !== null">
                    {{ w('dev.startup', { ms: Math.round(row.startup_ms) }) }}
                  </span>
                  <span>{{ w('dev.lag', { ms: round1(numField(row.watchdog_profile, 'event_loop_lag_ms_p95')) }) }}</span>
                  <span>{{ w('dev.blocks', { count: intField(row.watchdog_profile, 'blocking_events_count') }) }}</span>
                  <span>{{ w('dev.threads', { count: intField(row.watchdog_profile, 'spawned_threads') }) }}</span>
                  <span v-if="row.lazy_activation?.idle_seconds !== null && row.lazy_activation?.idle_seconds !== undefined">
                    {{ w('dev.idle', { sec: Math.round(row.lazy_activation.idle_seconds) }) }}
                  </span>
                  <router-link class="rt-link" :to="`/logs/${encodeURIComponent(row.plugin_id)}`">
                    {{ w('dev.openLogs') }}
                  </router-link>
                </div>

                <ul
                  v-if="(row.eligibility?.findings?.length ?? 0) > 0"
                  class="rt-findings-list"
                >
                  <li
                    v-for="(f, idx) in row.eligibility!.findings.slice(0, 8)"
                    :key="`${row.plugin_id}-finding-${idx}`"
                    class="rt-mono"
                  >{{ f.file || '.' }}{{ f.line ? `:${f.line}` : '' }} · {{ f.code || f.kind }} {{ f.symbol || f.detail || '' }}</li>
                </ul>
              </div>
            </FoldRow>
          </div>
        </section>
      </div>
    </NavPage>

    <!-- Create custom pool dialog -->
    <el-dialog
      v-model="createPoolVisible"
      :title="w('pool.createTitle')"
      width="460px"
      destroy-on-close
      data-testid="create-pool-dialog"
    >
      <form class="rt-pool-form" @submit.prevent="submitCreatePool">
        <label class="rt-field" for="rt-pool-id">
          <span class="rt-field__label">{{ w('pool.poolIdLabel') }}</span>
          <el-input
            id="rt-pool-id"
            v-model="poolForm.pool_id"
            :placeholder="w('pool.poolIdPlaceholder')"
            maxlength="64"
            data-testid="pool-id-input"
          />
          <span class="rt-field__hint">{{ w('pool.poolIdHint') }}</span>
        </label>

        <div class="rt-field-grid">
          <label class="rt-field" for="rt-pool-max">
            <span class="rt-field__label">{{ w('pool.maxPluginsLabel') }}</span>
            <el-input-number
              id="rt-pool-max"
              v-model="poolForm.max_plugins"
              :min="1"
              :max="64"
              controls-position="right"
            />
          </label>

          <label class="rt-field" for="rt-pool-sens">
            <span class="rt-field__label">{{ w('pool.sensitivityLabel') }}</span>
            <el-select id="rt-pool-sens" v-model="poolForm.watchdog_sensitivity">
              <el-option value="standard" :label="w('pool.sensitivities.standard')" />
              <el-option value="strict" :label="w('pool.sensitivities.strict')" />
              <el-option value="relaxed" :label="w('pool.sensitivities.relaxed')" />
            </el-select>
          </label>
        </div>

        <label class="rt-field-check nk-check">
          <input v-model="poolForm.auto_demote" type="checkbox" />
          <i class="nk-pawmark" aria-hidden="true" />
          <span class="nk-capbox">{{ w('pool.autoDemoteLabel') }}</span>
        </label>

        <label class="rt-field" for="rt-pool-desc">
          <span class="rt-field__label">{{ w('pool.descriptionLabel') }}</span>
          <el-input
            id="rt-pool-desc"
            v-model="poolForm.description"
            :placeholder="w('pool.descriptionPlaceholder')"
            maxlength="240"
          />
        </label>
      </form>

      <template #footer>
        <el-button text :disabled="busyKey !== null" @click="createPoolVisible = false">
          {{ w('pool.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="busyKey === 'pool:create'"
          :disabled="!poolIdValid || busyKey !== null"
          data-testid="submit-create-pool"
          @click="submitCreatePool"
        >{{ w('pool.save') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import FoldRow from '@/components/console/FoldRow.vue'
import NavPage, { type NavPageItem } from '@/components/console/NavPage.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import DeveloperAdvisoryList from '@/components/runtime/DeveloperAdvisoryList.vue'
import {
  applyRuntimeAdvisory,
  clearPluginDemotion,
  createRuntimePool,
  deleteRuntimePool,
  dismissRuntimeAdvisory,
  getRuntimeAdvisories,
  getRuntimeOverview,
  setPluginRuntimeAssignment,
  undismissRuntimeAdvisory,
  updateFaultReporting,
  updateRuntimeSettings,
  type AdvisoryAction,
  type FailedMigration,
  type RuntimeAdvisory,
  type RuntimeAdvisoriesSummary,
  type RuntimeOverviewResponse,
  type RuntimePluginRow,
  type RuntimePoolView,
  type TargetActivationMode,
  type TargetIsolationMode,
  type WatchdogSensitivity,
} from '@/api/runtimeScheduler'
import { useRuntimeSchedulerWords } from '@/i18n/runtime-scheduler/words'

interface AssignmentDraft {
  target_mode: TargetIsolationMode
  pool_id: string | null
  lock_assignment: boolean
  activation_mode: TargetActivationMode
  idle_freeze_seconds: number | null
}

interface PendingDrainInfo {
  pool_id: string
  failed_migrations: FailedMigration[]
  remaining_plugins: string[]
  pid: number | null
}

const POOL_ID_RE = /^[a-z][a-z0-9_-]{0,63}$/

const route = useRoute()
const router = useRouter()
const { w } = useRuntimeSchedulerWords()

const leaving = computed(() => route.name !== 'RuntimeScheduler')
const activeView = ref<'user' | 'developer'>(route.query.view === 'developer' ? 'developer' : 'user')
const selectedDevPlugin = ref(typeof route.query.plugin === 'string' ? route.query.plugin : '')

const overview = ref<RuntimeOverviewResponse | null>(null)
const advisories = ref<RuntimeAdvisory[]>([])
const advisorySummary = ref<RuntimeAdvisoriesSummary | null>(null)
const loading = ref(false)
const advisoriesLoading = ref(false)
const advisoriesLoadFailed = ref(false)
const busyKey = ref<string | null>(null)
const busyAdvisoryId = computed<string | null>(() => {
  const key = busyKey.value
  if (!key) return null
  if (key.startsWith('dismiss:')) return key.slice('dismiss:'.length)
  if (key.startsWith('restore:')) return key.slice('restore:'.length)
  return null
})
const showDismissed = ref(false)
const openedDevRows = reactive(new Set<string>())
const drafts = reactive<Record<string, AssignmentDraft>>({})
const dirtyDrafts = reactive(new Set<string>())
const pendingDrainByPool = reactive<Record<string, PendingDrainInfo>>({})
const userTabRef = ref<HTMLButtonElement | null>(null)
const devTabRef = ref<HTMLButtonElement | null>(null)

const createPoolVisible = ref(false)
const poolForm = reactive({
  pool_id: '',
  max_plugins: 16,
  watchdog_sensitivity: 'standard' as WatchdogSensitivity,
  auto_demote: true,
  description: '',
})

const poolIdValid = computed(() => POOL_ID_RE.test(poolForm.pool_id.trim()))

const navItems = computed<NavPageItem[]>(() => {
  if (!overview.value) return []
  if (activeView.value === 'developer') {
    return [
      { id: 'rt-dev-advisories', label: w('sections.devAdvisories') },
      { id: 'rt-dev-matrix', label: w('sections.devMatrix') },
    ]
  }
  return [
    { id: 'rt-advisories', label: w('sections.advisories') },
    { id: 'rt-pools', label: w('sections.pools') },
    { id: 'rt-processes', label: w('sections.processes') },
    { id: 'rt-assignments', label: w('sections.assignments') },
    { id: 'rt-settings', label: w('sections.settings') },
  ]
})

const userAdvisories = computed(() =>
  advisories.value.filter((item) => item.audience === 'user' && (showDismissed.value || !item.dismissed)),
)
const devAdvisories = computed(() =>
  advisories.value.filter((item) => item.audience === 'developer' && (showDismissed.value || !item.dismissed)),
)
const filteredDevAdvisories = computed(() => {
  const pid = selectedDevPlugin.value.trim()
  if (!pid) return devAdvisories.value
  return devAdvisories.value.filter((item) => item.plugin_id === pid)
})
const filteredDevPlugins = computed(() => {
  const list = overview.value?.plugins ?? []
  const pid = selectedDevPlugin.value.trim()
  return pid ? list.filter((row) => row.plugin_id === pid) : list
})

const userActiveCount = computed(() => advisorySummary.value?.user_active ?? 0)
const devActiveCount = computed(() => advisorySummary.value?.developer_active ?? 0)
const activeAdvisoryTotal = computed(() => userActiveCount.value + devActiveCount.value)
const estimatedSavingsMb = computed(() => advisorySummary.value?.estimated_savings_mb ?? 0)
const dismissedUserCount = computed(() =>
  advisories.value.filter((item) => item.audience === 'user' && item.dismissed).length,
)
const dismissedDevCount = computed(() =>
  advisories.value.filter((item) => item.audience === 'developer' && item.dismissed).length,
)

const processCount = computed(() => {
  const g = overview.value?.global
  if (typeof g?.process_count === 'number') return g.process_count
  return overview.value?.processes?.length ?? 0
})

const formattedMemory = computed(() => {
  const g = overview.value?.global
  const uss = typeof g?.total_memory_uss_mb === 'number' ? g.total_memory_uss_mb : null
  const rss = typeof g?.total_memory_mb === 'number' ? g.total_memory_mb : 0
  return `${round1(uss ?? rss)} MB`
})

const dedicatedProcesses = computed(() =>
  (overview.value?.processes ?? []).filter((proc) => !proc.pool_id),
)

const drainingPools = computed<PendingDrainInfo[]>(() => {
  const configuredIds = new Set((overview.value?.pools ?? []).map((pool) => pool.pool_id))
  const byPool = new Map<string, PendingDrainInfo>()
  for (const proc of overview.value?.processes ?? []) {
    const poolId = (proc.pool_id || '').trim()
    if (!poolId || configuredIds.has(poolId)) continue
    const prev = Object.prototype.hasOwnProperty.call(pendingDrainByPool, poolId)
      ? pendingDrainByPool[poolId]
      : undefined
    byPool.set(poolId, {
      pool_id: poolId,
      failed_migrations: prev?.failed_migrations ?? [],
      remaining_plugins:
        prev && prev.remaining_plugins.length > 0 ? prev.remaining_plugins : proc.plugin_ids,
      pid: proc.pid,
    })
  }
  for (const entry of Object.values(pendingDrainByPool)) {
    if (!byPool.has(entry.pool_id)) {
      byPool.set(entry.pool_id, entry)
    }
  }
  return Array.from(byPool.values())
})

const standbyPlugins = computed(() =>
  (overview.value?.plugins ?? []).filter((row) => row.lazy_activation?.standby === true),
)

const standbyShellCount = computed(() => Number(overview.value?.standby_pool?.ready_count ?? 0))
const standbyShellClaims = computed(() => Number(overview.value?.standby_pool?.claimed_total ?? 0))

const pluginNameMap = computed(() => {
  const map = new Map<string, string>()
  for (const row of overview.value?.plugins ?? []) {
    map.set(row.plugin_id, row.name || row.plugin_id)
  }
  return map
})

function pluginNameOf(pid: string): string {
  return pluginNameMap.value.get(pid) ?? pid
}

function round1(val: number): number {
  return Math.round(val * 10) / 10
}

function poolMemoryMb(pool: RuntimePoolView): number | null {
  if (!pool.metrics) return null
  const val = pool.metrics.memory_uss_mb ?? pool.metrics.memory_mb
  return typeof val === 'number' ? round1(val) : null
}

function numField(obj: Record<string, unknown> | null, key: string): number {
  const v = obj?.[key]
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

function intField(obj: Record<string, unknown> | null, key: string): number {
  return Math.round(numField(obj, key))
}

function demotionOf(row: RuntimePluginRow) {
  if (row.placement && 'active_demotion' in row.placement) {
    return row.placement.active_demotion ?? null
  }
  const rec = overview.value?.watchdog_demotions?.[row.plugin_id] ?? null
  if (!rec) return null
  const currentVersion = (row.version || row.eligibility?.plugin_version || '').trim()
  const demotedVersion = (rec.plugin_version || '').trim()
  if (currentVersion && demotedVersion && currentVersion !== demotedVersion) {
    return null
  }
  return rec
}

function canShare(row: RuntimePluginRow): boolean {
  return row.eligibility?.technically_eligible === true
}

function isTrustRestrictedForShared(row: RuntimePluginRow): boolean {
  if (!canShare(row)) return false
  return (
    row.eligibility?.auto_shared_eligible === false
    || (row.eligibility?.trust_blocked_reasons?.length ?? 0) > 0
  )
}

function isAutoSharedEligible(row: RuntimePluginRow): boolean {
  return canShare(row) && !isTrustRestrictedForShared(row)
}

function isCrossTierPoolOverride(row: RuntimePluginRow, poolId: string | null | undefined): boolean {
  const selectedPool = (poolId || '').trim()
  if (!selectedPool) return false
  const defaultPool = (row.eligibility?.default_pool_id || '').trim()
  if (!defaultPool) return false
  return selectedPool !== defaultPool
}

function hardBlockedText(row: RuntimePluginRow): string {
  const reasons = row.eligibility?.hard_blocked_reasons ?? []
  return reasons.length > 0 ? reasons.join(', ') : ''
}

function trustBlockedText(row: RuntimePluginRow): string {
  const reasons = row.eligibility?.trust_blocked_reasons ?? []
  return reasons.length > 0 ? reasons.join(', ') : ''
}

function formatFailedMigrations(failed: FailedMigration[]): string {
  if (failed.length === 0) return ''
  return failed.map((item) => `${pluginNameOf(item.plugin_id)}: ${item.error}`).join('; ')
}

function rowStateKind(row: RuntimePluginRow): StateKind {
  if (row.running) return 'on'
  if (row.lazy_activation?.standby) return 'standby'
  return 'off'
}

function rowStateText(row: RuntimePluginRow): string {
  if (row.running && row.running_pool_id) {
    return w('assignment.states.runningShared', { pool: row.running_pool_id })
  }
  if (row.running) return w('assignment.states.runningDedicated')
  if (row.lazy_activation?.standby) return w('assignment.states.standby')
  return w('assignment.states.stopped')
}

function devSummaryHint(row: RuntimePluginRow): string {
  const parts: string[] = []
  parts.push(rowStateText(row))
  const blocks = intField(row.watchdog_profile, 'blocking_events_count')
  if (blocks > 0) parts.push(w('dev.blocks', { count: blocks }))
  const lag = round1(numField(row.watchdog_profile, 'event_loop_lag_ms_p95'))
  if (lag > 0) parts.push(w('dev.lag', { ms: lag }))
  return parts.join(' · ')
}

function markDraftDirty(pluginId: string) {
  dirtyDrafts.add(pluginId)
}

function buildDraft(row: RuntimePluginRow, fallbackPool: string): AssignmentDraft {
  const ov = row.user_override
  return {
    target_mode: ov?.target_mode ?? 'auto',
    pool_id: ov?.pool_id ?? row.eligibility?.default_pool_id ?? fallbackPool,
    lock_assignment: ov?.lock_assignment ?? false,
    activation_mode: ov?.activation_mode ?? 'auto',
    idle_freeze_seconds: ov?.idle_freeze_seconds ?? null,
  }
}

function syncDrafts(
  rows: RuntimePluginRow[],
  pools: RuntimePoolView[],
  forcePluginIds?: ReadonlySet<string>,
) {
  const fallbackPool = pools[0]?.pool_id ?? 'market_shared'
  for (const row of rows) {
    if (dirtyDrafts.has(row.plugin_id) && !forcePluginIds?.has(row.plugin_id)) {
      continue
    }
    drafts[row.plugin_id] = buildDraft(row, fallbackPool)
    dirtyDrafts.delete(row.plugin_id)
  }
}

function draftFor(row: RuntimePluginRow): AssignmentDraft {
  if (!drafts[row.plugin_id]) {
    const fallbackPool = overview.value?.pools?.[0]?.pool_id ?? 'market_shared'
    drafts[row.plugin_id] = {
      target_mode: 'auto',
      pool_id: row.eligibility?.default_pool_id ?? fallbackPool,
      lock_assignment: false,
      activation_mode: 'auto',
      idle_freeze_seconds: null,
    }
  }
  return drafts[row.plugin_id]!
}

function advisoryText(item: RuntimeAdvisory, field: 'title' | 'desc'): string {
  const key = `advisory.rules.${item.code}.${field}`
  const rendered = w(key, item.params || {})
  return rendered === key ? item.code : rendered
}

function advisoryActionLabel(actionId: string): string {
  const key = `advisory.actions.${actionId}`
  const rendered = w(key)
  return rendered === key ? actionId : rendered
}

function setView(view: 'user' | 'developer') {
  if (activeView.value === view) return
  activeView.value = view
  const nextQuery = { ...route.query }
  if (view === 'developer') nextQuery.view = 'developer'
  else delete nextQuery.view
  void router.replace({ query: nextQuery })
}

function onViewTabKeydown(event: KeyboardEvent, current: 'user' | 'developer') {
  let next: 'user' | 'developer' | null = null
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    next = current === 'user' ? 'developer' : 'user'
  } else if (event.key === 'Home') {
    next = 'user'
  } else if (event.key === 'End') {
    next = 'developer'
  }
  if (!next) return
  event.preventDefault()
  setView(next)
  ;(next === 'user' ? userTabRef.value : devTabRef.value)?.focus()
}

function setDevRowOpen(pluginId: string, open: boolean) {
  if (open) openedDevRows.add(pluginId)
  else openedDevRows.delete(pluginId)
}

let loadSeq = 0
let advSeq = 0
async function loadAll(refreshTelemetry = true, forceDraftIds?: ReadonlySet<string>) {
  const seq = ++loadSeq
  const myAdvSeq = ++advSeq
  loading.value = true
  try {
    const [ovRes, advRes] = await Promise.allSettled([
      getRuntimeOverview(refreshTelemetry),
      getRuntimeAdvisories({ include_dismissed: true, refresh_telemetry: false }),
    ])
    if (seq !== loadSeq) return
    if (ovRes.status === 'fulfilled') {
      const ov = ovRes.value
      overview.value = ov
      if (refreshTelemetry) {
        const livePoolIds = new Set<string>([
          ...(ov.pools ?? []).map((p) => p.pool_id),
          ...(ov.processes ?? []).map((p) => p.pool_id).filter((id): id is string => Boolean(id)),
        ])
        for (const poolId of Object.keys(pendingDrainByPool)) {
          if (!livePoolIds.has(poolId)) {
            delete pendingDrainByPool[poolId]
          }
        }
      }
      syncDrafts(ov.plugins ?? [], ov.pools ?? [], forceDraftIds)
    } else {
      console.warn('[runtime-scheduler] overview load failed', ovRes.reason)
    }
    if (myAdvSeq === advSeq) {
      if (advRes.status === 'fulfilled') {
        advisories.value = Array.isArray(advRes.value?.advisories) ? advRes.value.advisories : []
        advisorySummary.value = advRes.value?.summary ?? null
        advisoriesLoadFailed.value = false
      } else {
        advisoriesLoadFailed.value = true
        console.warn('[runtime-scheduler] advisories load failed', advRes.reason)
      }
    }
  } finally {
    if (seq === loadSeq) loading.value = false
    if (myAdvSeq === advSeq) advisoriesLoading.value = false
  }
}

async function retryAdvisories() {
  const myAdvSeq = ++advSeq
  advisoriesLoading.value = true
  try {
    const adv = await getRuntimeAdvisories({ include_dismissed: true, refresh_telemetry: false })
    if (myAdvSeq !== advSeq) return
    advisories.value = Array.isArray(adv?.advisories) ? adv.advisories : []
    advisorySummary.value = adv?.summary ?? null
    advisoriesLoadFailed.value = false
  } catch (error) {
    if (myAdvSeq === advSeq) {
      advisoriesLoadFailed.value = true
      console.warn('[runtime-scheduler] advisories retry failed', error)
    }
  } finally {
    if (myAdvSeq === advSeq) advisoriesLoading.value = false
  }
}

function toggleShowDismissed() {
  showDismissed.value = !showDismissed.value
}

async function runUserAdvisoryAction(item: RuntimeAdvisory, action: AdvisoryAction) {
  if (action.kind === 'navigate') {
    if (action.payload?.action === 'open_create_pool') {
      openCreatePoolDialog()
      return
    }
    const path = typeof action.payload?.path === 'string' ? action.payload.path : ''
    if (path) void router.push(path)
    return
  }
  if (action.kind !== 'apply' || busyKey.value !== null) return
  busyKey.value = `${item.id}:${action.action_id}`
  try {
    await applyRuntimeAdvisory(item.id, action.action_id)
    if (item.plugin_id) dirtyDrafts.delete(item.plugin_id)
    ElMessage.success(w('advisory.applied'))
    await loadAll(false, item.plugin_id ? new Set([item.plugin_id]) : undefined)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function dismissOne(advisoryId: string) {
  if (busyKey.value !== null) return
  busyKey.value = `dismiss:${advisoryId}`
  try {
    await dismissRuntimeAdvisory(advisoryId)
    ElMessage.success(w('advisory.dismissed'))
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function restoreOne(advisoryId: string) {
  if (busyKey.value !== null) return
  busyKey.value = `restore:${advisoryId}`
  try {
    await undismissRuntimeAdvisory(advisoryId)
    ElMessage.success(w('advisory.restored'))
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function saveAssignmentFor(row: RuntimePluginRow) {
  if (busyKey.value !== null) return
  const draft = draftFor(row)
  const isChangedSharedTarget = (
    draft.target_mode === 'shared'
    && (
      row.user_override?.target_mode !== 'shared'
      || row.user_override?.pool_id !== draft.pool_id
    )
  )
  const needsTrustOverrideConfirm = isChangedSharedTarget && isTrustRestrictedForShared(row)
  const needsCrossTierConfirm = (
    isChangedSharedTarget
    && !isTrustRestrictedForShared(row)
    && isCrossTierPoolOverride(row, draft.pool_id)
  )
  if (needsTrustOverrideConfirm) {
    const name = row.name || row.plugin_id
    const pool = draft.pool_id || overview.value?.pools?.[0]?.pool_id || 'market_shared'
    const reasons = trustBlockedText(row) || w('assignment.trustUnknownReason')
    try {
      await ElMessageBox.confirm(
        w('assignment.trustOverrideConfirm', { name, pool, reasons }),
        w('assignment.trustOverrideTitle'),
        {
          type: 'warning',
          confirmButtonText: w('assignment.trustOverrideProceed'),
          cancelButtonText: w('pool.cancel'),
        },
      )
    } catch {
      return
    }
  } else if (needsCrossTierConfirm) {
    const name = row.name || row.plugin_id
    const pool = draft.pool_id || ''
    const defaultPool = row.eligibility?.default_pool_id || ''
    try {
      await ElMessageBox.confirm(
        w('assignment.crossTierConfirm', { name, pool, defaultPool }),
        w('assignment.crossTierTitle'),
        {
          type: 'warning',
          confirmButtonText: w('assignment.trustOverrideProceed'),
          cancelButtonText: w('pool.cancel'),
        },
      )
    } catch {
      return
    }
  }
  busyKey.value = `assign:${row.plugin_id}`
  try {
    await setPluginRuntimeAssignment(row.plugin_id, {
      target_mode: draft.target_mode,
      pool_id: draft.target_mode === 'shared' ? draft.pool_id : null,
      lock_assignment: draft.lock_assignment,
      activation_mode: draft.activation_mode,
      apply_now: true,
    })
    dirtyDrafts.delete(row.plugin_id)
    ElMessage.success(w('assignment.saved', { name: row.name || row.plugin_id }))
    await loadAll(false, new Set([row.plugin_id]))
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function clearDemotionFor(row: RuntimePluginRow) {
  if (busyKey.value !== null) return
  busyKey.value = `clear:${row.plugin_id}`
  try {
    await clearPluginDemotion(row.plugin_id, true)
    ElMessage.success(w('assignment.demotionCleared', { name: row.name || row.plugin_id }))
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

function openCreatePoolDialog() {
  if (busyKey.value !== null) return
  poolForm.pool_id = ''
  poolForm.max_plugins = 16
  poolForm.watchdog_sensitivity = 'standard'
  poolForm.auto_demote = true
  poolForm.description = ''
  createPoolVisible.value = true
}

async function submitCreatePool() {
  if (!poolIdValid.value || busyKey.value !== null) return
  const poolId = poolForm.pool_id.trim()
  busyKey.value = 'pool:create'
  try {
    await createRuntimePool({
      pool_id: poolId,
      max_plugins: poolForm.max_plugins,
      watchdog_sensitivity: poolForm.watchdog_sensitivity,
      auto_demote: poolForm.auto_demote,
      description: poolForm.description.trim(),
    })
    createPoolVisible.value = false
    ElMessage.success(w('pool.created', { pool: poolId }))
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function executeDeleteOrDrainPool(poolId: string) {
  busyKey.value = `pool:del:${poolId}`
  try {
    const res = await deleteRuntimePool(poolId, true)
    const incomplete = res?.success === false || res?.pending_drain === true
    if (incomplete) {
      const failed: FailedMigration[] = Array.isArray(res?.failed_migrations)
        ? res.failed_migrations.filter(
            (entry): entry is FailedMigration =>
              Boolean(
                entry
                && typeof entry === 'object'
                && typeof entry.plugin_id === 'string'
                && typeof entry.error === 'string',
              ),
          )
        : []
      const remaining = Array.isArray(res?.remaining_plugins)
        ? res.remaining_plugins
        : failed.map((entry) => entry.plugin_id)
      pendingDrainByPool[poolId] = {
        pool_id: poolId,
        failed_migrations: failed,
        remaining_plugins: remaining,
        pid: null,
      }
      const detail = formatFailedMigrations(failed)
      ElMessage.warning(
        detail
          ? w('pool.drainIncompleteDetail', { pool: poolId, detail })
          : w('pool.drainIncomplete', { pool: poolId }),
      )
    } else {
      delete pendingDrainByPool[poolId]
      ElMessage.success(w('pool.deleted', { pool: poolId }))
    }
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function confirmDeletePool(pool: RuntimePoolView) {
  if (busyKey.value !== null) return
  try {
    await ElMessageBox.confirm(w('pool.deleteConfirm', { pool: pool.pool_id }), w('pool.delete'), {
      type: 'warning',
      confirmButtonText: w('pool.delete'),
      cancelButtonText: w('pool.cancel'),
    })
  } catch {
    return
  }
  await executeDeleteOrDrainPool(pool.pool_id)
}

async function retryDrainPool(poolId: string) {
  if (busyKey.value !== null) return
  await executeDeleteOrDrainPool(poolId)
}

async function toggleSharedHost(enabled: boolean) {
  if (busyKey.value !== null) return
  busyKey.value = 'settings:shared'
  try {
    await updateRuntimeSettings(enabled, false)
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

async function toggleFaultReporting(enabled: boolean) {
  if (busyKey.value !== null) return
  busyKey.value = 'settings:fault'
  try {
    await updateFaultReporting(enabled)
    await loadAll(false)
  } catch {
    ElMessage.error(w('advisory.failed'))
  } finally {
    busyKey.value = null
  }
}

watch(
  () => route.query.view,
  (view) => {
    activeView.value = view === 'developer' ? 'developer' : 'user'
  },
)

watch(
  () => route.query.plugin,
  (plugin) => {
    selectedDevPlugin.value = typeof plugin === 'string' ? plugin : ''
  },
)

onMounted(() => {
  void loadAll(true)
})
</script>

<style scoped>
.rt-page {
  padding-bottom: var(--nk-s-10);
}
.rt-bar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--nk-s-4);
  flex-wrap: wrap;
  margin-bottom: var(--nk-s-4);
}
.rt-bar__left {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  min-width: 0;
}
.rt-lead {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.rt-bar__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
}
.rt-seg {
  align-self: flex-start;
  display: inline-flex;
  padding: 3px;
  gap: 2px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-sunken);
  border: var(--nk-stroke) solid var(--nk-line);
}
.rt-seg > button {
  display: inline-flex;
  align-items: center;
  height: 30px;
  padding: 0 14px;
  border: 0;
  border-radius: var(--nk-r-pill);
  background: transparent;
  cursor: pointer;
  color: var(--nk-ink-2);
  font: 500 var(--nk-fs-sm)/1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .12em);
  white-space: nowrap;
  transition: background-color var(--nk-t-base), color var(--nk-t-base), filter var(--nk-t-base), transform var(--nk-t-fast) var(--nk-ease);
}
.rt-seg > button:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}
.rt-seg > button:active {
  transform: scale(var(--nk-press));
}
.rt-seg > button.is-active {
  color: var(--nk-on-lit);
  background: var(--nk-lit);
  box-shadow: var(--nk-lit-glow);
}
.rt-seg > button.is-active:hover {
  filter: var(--nk-hover);
}
.rt-seg > button.is-active .rt-pill {
  background: color-mix(in srgb, var(--nk-on-lit) 22%, transparent);
  color: var(--nk-on-lit);
}
.rt-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  margin-inline-start: 6px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0;
}
.rt-kpis {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-4) var(--nk-s-6);
  margin: 0 0 var(--nk-s-5);
  padding: var(--nk-s-3) 0;
  border-top: 1px solid var(--nk-line);
  border-bottom: 1px solid var(--nk-line);
}
.rt-kpi {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
}
.rt-kpi__label {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}
.rt-kpi__val {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-card);
  font-variant-numeric: tabular-nums;
}
.rt-kpi--accent .rt-kpi__val {
  color: var(--nk-primary-ink);
}
.rt-state {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  padding: var(--nk-s-6) 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
}
.rt-paper {
  padding: var(--nk-s-2) var(--nk-s-6);
}
.rt-section {
  padding: var(--nk-s-5) 0;
}
.rt-section + .rt-section {
  border-top: 1px solid var(--nk-line);
}
.rt-section__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
  margin-bottom: var(--nk-s-4);
}
.rt-section__title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
}
.rt-muted {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}
.rt-mono {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}
.rt-link {
  background: none;
  border: 0;
  padding: 0;
  cursor: pointer;
  color: var(--nk-primary-ink);
  font: var(--nk-type-note);
  font-weight: 500;
  text-decoration: underline;
  text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent);
  text-underline-offset: 4px;
}
.rt-link:hover {
  text-decoration-color: currentColor;
}
.rt-link-plain {
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  text-decoration: none;
}
.rt-link-plain:hover {
  color: var(--nk-primary-ink);
}
.rt-chip {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 9px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  white-space: nowrap;
}
.rt-chip--accent {
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
}
.rt-chip--warn {
  background: var(--nk-warn-soft);
  color: var(--nk-warn);
}
.rt-adv-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.rt-adv-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
  padding: var(--nk-s-3) var(--nk-s-4);
  margin-bottom: var(--nk-s-3);
  border-radius: var(--nk-r-row);
  background: var(--nk-warn-soft);
  color: var(--nk-ink);
  font: var(--nk-type-hint);
}
.rt-adv {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: var(--nk-s-3);
  align-items: start;
  padding: var(--nk-s-3) 0;
}
.rt-adv + .rt-adv {
  border-top: 1px solid var(--nk-line);
}
.rt-adv--dismissed {
  opacity: 0.6;
}
.rt-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-top: 7px;
  background: var(--nk-primary);
}
.rt-dot--warn {
  background: var(--nk-warn);
}
.rt-dot--info {
  background: var(--nk-dot-ok);
}
.rt-adv__main {
  min-width: 0;
}
.rt-adv__title {
  margin: 0;
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}
.rt-adv__desc {
  margin: 4px 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.rt-adv__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
  justify-content: flex-end;
}
.rt-pool-list,
.rt-proc-list,
.rt-assign-list {
  display: flex;
  flex-direction: column;
}
.rt-pool-row,
.rt-proc-row,
.rt-assign-row {
  padding: var(--nk-s-4) 0;
}
.rt-pool-row + .rt-pool-row,
.rt-proc-row + .rt-proc-row,
.rt-assign-row + .rt-assign-row {
  border-top: 1px solid var(--nk-line);
}
.rt-pool-row__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
}
.rt-pool-row__id,
.rt-pool-row__metrics {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
}
.rt-pool-row__name {
  color: var(--nk-ink);
  font-weight: 600;
}
.rt-pool-row__desc {
  margin: 6px 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
}
.rt-pool-row--draining {
  border-inline-start: 3px solid var(--nk-warn);
  padding-inline-start: var(--nk-s-3);
}
.rt-members {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  margin-top: var(--nk-s-3);
}
.rt-member-chip {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font: var(--nk-type-note);
  text-decoration: none;
}
.rt-member-chip:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
}
.rt-proc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
}
.rt-proc-row__main,
.rt-proc-row__stats {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
}
.rt-standby-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-3);
}
.rt-assign-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
  flex-wrap: wrap;
}
.rt-assign-row__info {
  min-width: 220px;
  flex: 1 1 260px;
}
.rt-assign-row__title {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
}
.rt-assign-row__meta {
  margin: 4px 0 0;
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
}
.rt-assign-row__controls {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
}
.rt-ctl-mode {
  width: 128px;
}
.rt-ctl-pool {
  width: 144px;
}
.rt-ctl-act {
  width: 128px;
}
.rt-ctl-filter {
  width: 210px;
}
.rt-lock-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font: var(--nk-type-note);
  color: var(--nk-ink-2);
  cursor: pointer;
}
.rt-setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
  padding: var(--nk-s-3) 0;
}
.rt-setting-row + .rt-setting-row {
  border-top: 1px solid var(--nk-line);
}
.rt-setting-row__title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-row);
}
.rt-setting-row__hint {
  margin: 3px 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
}
.rt-dev-filters {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  flex-wrap: wrap;
}
.rt-dev-detail {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding: var(--nk-s-2) 0;
}
.rt-dev-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-3) var(--nk-s-4);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
}
.rt-findings-list {
  list-style: none;
  margin: 0;
  padding: 0 0 0 var(--nk-s-3);
  border-left: 2px solid var(--nk-line);
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--nk-ink-2);
  font-size: 12px;
}
.rt-pool-form {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
}
.rt-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.rt-field__label {
  color: var(--nk-ink);
  font: var(--nk-type-note);
  font-weight: 500;
}
.rt-field__hint {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
}
.rt-field-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--nk-s-3);
}
.rt-field-check {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--nk-ink);
  font: var(--nk-type-note);
  cursor: pointer;
}
@media (max-width: 720px) {
  .rt-paper {
    padding: var(--nk-s-2) var(--nk-s-4);
  }
  .rt-adv {
    grid-template-columns: auto minmax(0, 1fr);
  }
  .rt-adv__actions {
    grid-column: 2;
    justify-content: flex-start;
  }
  .rt-field-grid {
    grid-template-columns: 1fr;
  }
}
</style>
