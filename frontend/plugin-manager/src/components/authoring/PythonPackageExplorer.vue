<template>
  <section class="authoring-details-panel package-explorer-card nk-card" data-testid="python-package-explorer">
    <header class="package-explorer-card__header">
      <h3>
        <span class="nk-capbox">{{ t('pythonPackages.installed') }}</span>
        <span class="package-explorer-card__count">({{ packages.length }})</span>
      </h3>
    </header>

    <div v-if="graph.nodes.length" class="package-explorer">
      <aside class="package-explorer-tree" :aria-label="t('pythonPackages.dependencyTree')">
        <el-input
          v-model="search"
          :placeholder="t('pythonPackages.search')"
          :aria-label="t('pythonPackages.search')"
          clearable
        />
        <el-tree
          :key="treeKey"
          :data="searchResults?.items ?? rootItems"
          :props="treeProps"
          node-key="key"
          :lazy="!search.trim()"
          :load="loadChildren"
          :default-expanded-keys="[...expandedKeys]"
          :default-expand-all="!!search.trim()"
          :expand-on-click-node="false"
          :current-node-key="selectedKey"
          highlight-current
          :empty-text="t('pythonPackages.empty')"
          @node-click="selectPackage"
          @node-expand="rememberExpanded"
          @node-collapse="rememberCollapsed"
        >
          <template #default="{ data }">
            <span
              class="package-tree-row"
              :class="{ 'package-tree-row--selected': data.id === selectedId }"
              :data-package-id="data.id"
              :title="data.label"
            >
              <span class="package-tree-name">{{ data.label }}</span>
              <span v-if="data.cycle" class="package-tree-note">{{
                t('pythonPackages.cycleReference')
              }}</span>
              <span v-else-if="data.status === 'missing'" class="package-tree-warning">{{
                t('pythonPackages.missing')
              }}</span>
              <span v-else-if="data.status === 'version_mismatch'" class="package-tree-warning">{{
                t('pythonPackages.incompatible')
              }}</span>
              <span v-else class="package-tree-version">{{ nodes.get(data.id)?.version }}</span>
              <span
                v-if="(nodes.get(data.id)?.required_by.length ?? 0) > 1"
                class="package-tree-shared"
                >{{ t('pythonPackages.sharedDependency') }}</span
              >
            </span>
          </template>
        </el-tree>
        <p v-if="searchResults?.truncated" class="authoring-small authoring-muted package-tree-limit">
          {{ t('pythonPackages.searchLimited') }}
        </p>
      </aside>

      <article
        class="package-explorer-details"
        aria-live="polite"
        data-testid="python-package-info"
      >
        <template v-if="selected">
          <header class="package-info-heading">
            <h4>{{ selected.name }}</h4>
            <span
              class="package-info-version"
              :class="{ 'package-info-version--missing': !selected.version }"
            >
              <span
                v-if="!selected.version"
                class="package-info-dot package-info-dot--warn"
                aria-hidden="true"
              />
              <span>{{ selected.version || t('pythonPackages.missing') }}</span>
            </span>
          </header>

          <p v-if="installedPackage?.summary" class="package-info-summary">
            {{ installedPackage.summary }}
          </p>

          <dl class="package-info-kv">
            <div class="package-info-kv__row">
              <dt>{{ t('pythonPackages.packageKind') }}</dt>
              <dd>{{ t(selected.direct ? 'pythonPackages.direct' : 'pythonPackages.other') }}</dd>
            </div>
            <div v-if="selected.declarations.length" class="package-info-kv__row">
              <dt>{{ t('pythonPackages.versionConstraint') }}</dt>
              <dd class="package-info-kv__codes">
                <code v-for="declaration in selected.declarations" :key="declaration">{{
                  declaration
                }}</code>
              </dd>
            </div>
            <div v-if="installedPackage?.requires_python" class="package-info-kv__row">
              <dt>{{ t('pythonPackages.requiresPython') }}</dt>
              <dd><code>{{ installedPackage.requires_python }}</code></dd>
            </div>
          </dl>

          <div class="package-info-section">
            <h5>{{ t('pythonPackages.requiredBy') }}</h5>
            <div class="package-info-parents">
              <template v-if="selected.direct || selected.required_by.length">
                <span v-if="selected.direct" class="package-info-parent package-info-parent--direct">{{
                  t('pythonPackages.projectUses')
                }}</span>
                <template v-for="(id, idx) in selected.required_by" :key="id">
                  <span
                    v-if="selected.direct || idx > 0"
                    class="package-info-sep"
                    aria-hidden="true"
                    >·</span
                  >
                  <code class="package-info-parent">{{ nodes.get(id)?.name || id }}</code>
                </template>
              </template>
              <span v-else class="authoring-muted authoring-small">{{
                t('pythonPackages.noKnownParent')
              }}</span>
            </div>
          </div>

          <div class="package-info-section">
            <h5>
              <span>{{ t('pythonPackages.packageNeeds') }}</span>
              <span class="package-info-count">({{ selected.dependencies.length }})</span>
            </h5>
            <ul v-if="selected.dependencies.length" class="package-info-dependencies">
              <li v-for="edge in selected.dependencies" :key="edge.id">
                <div class="package-info-dep-head">
                  <span class="package-info-dep-name">{{
                    nodes.get(edge.id)?.name || edge.id
                  }}</span>
                  <span v-if="nodes.get(edge.id)?.version" class="package-info-dep-ver">{{
                    nodes.get(edge.id)?.version
                  }}</span>
                  <span v-if="edge.status !== 'satisfied'" class="package-info-dep-warn">
                    <span class="package-info-dot package-info-dot--warn" aria-hidden="true" />
                    <span>{{
                      t(
                        edge.status === 'missing'
                          ? 'pythonPackages.missing'
                          : 'pythonPackages.incompatible'
                      )
                    }}</span>
                  </span>
                </div>
                <code v-for="requirement in edge.requirements" :key="requirement">{{
                  requirement
                }}</code>
              </li>
            </ul>
            <p v-else class="authoring-muted authoring-small">{{
              t('pythonPackages.noDependencies')
            }}</p>
          </div>
        </template>
        <p v-else class="authoring-muted authoring-small">{{ t('pythonPackages.selectPackage') }}</p>
      </article>
    </div>

    <p v-else class="package-explorer-empty">{{ t('pythonPackages.empty') }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { InstalledPythonPackage, PythonDependencyGraph } from '@/api/projectPythonPackages'

interface TreeItem {
  key: string
  id: string
  label: string
  path: string[]
  leaf: boolean
  cycle: boolean
  status: string
  children?: TreeItem[]
}
const props = defineProps<{ graph: PythonDependencyGraph; packages: InstalledPythonPackage[] }>()
const { t } = useI18n()
const search = ref('')
const selectedId = ref('')
const selectedKey = ref('')
const expandedKeys = ref(new Set<string>())
const treeProps = { label: 'label', isLeaf: 'leaf' }
const nodes = computed(() => new Map(props.graph.nodes.map((node) => [node.id, node])))
const selected = computed(() => nodes.value.get(selectedId.value))
const installedPackage = computed(() =>
  props.packages.find((pkg) => packageId(pkg.name) === selectedId.value)
)
const signature = computed(() => JSON.stringify(props.graph))
const treeKey = computed(() => `${signature.value}:${search.value.trim().toLowerCase()}`)
const matches = computed(() => {
  const query = search.value.trim().toLowerCase()
  return new Set(
    props.graph.nodes
      .filter((node) => !query || node.name.toLowerCase().includes(query))
      .map((node) => node.id)
  )
})
const visibleIds = computed(() => {
  if (!search.value.trim()) return new Set(nodes.value.keys())
  const visible = new Set(matches.value)
  const pending = [...visible]
  while (pending.length)
    for (const parent of nodes.value.get(pending.pop()!)?.required_by ?? []) {
      if (!visible.has(parent)) {
        visible.add(parent)
        pending.push(parent)
      }
    }
  return visible
})
function packageId(name: string) {
  return name.toLowerCase().replace(/[-_.]+/g, '-')
}
function item(id: string, path: string[], status = 'satisfied'): TreeItem {
  const cycle = path.includes(id)
  const next = [...path, id]
  const node = nodes.value.get(id)!
  const children = node.dependencies.filter((edge) => visibleIds.value.has(edge.id))
  return {
    key: next.join('/'),
    id,
    label: node.name,
    path: next,
    leaf: cycle || !children.length,
    cycle,
    status: path.length ? status : node.status,
  }
}
const rootItems = computed(() =>
  [...props.graph.roots, ...props.graph.other_roots]
    .filter((id) => visibleIds.value.has(id))
    .map((id) => item(id, []))
)
// Shared dependencies can produce exponentially many paths during automatic expansion.
const MAX_SEARCH_ITEMS = 500
const searchResults = computed(() => {
  if (!search.value.trim()) return null
  let remaining = MAX_SEARCH_ITEMS
  let truncated = false
  function branch(id: string, path: string[], status?: string): TreeItem | null {
    if (!remaining) {
      truncated = true
      return null
    }
    remaining -= 1
    const result = item(id, path, status)
    result.children = []
    if (!result.leaf) {
      for (const edge of nodes.value.get(id)!.dependencies) {
        if (!visibleIds.value.has(edge.id)) continue
        const child = branch(edge.id, result.path, edge.status)
        if (!child) break
        result.children.push(child)
      }
    }
    return result
  }
  const items: TreeItem[] = []
  for (const root of rootItems.value) {
    const result = branch(root.id, [])
    if (!result) break
    items.push(result)
  }
  return { items, truncated }
})
function loadChildren(
  node: { level: number; data: TreeItem },
  resolve: (children: TreeItem[]) => void
) {
  if (node.level === 0) {
    resolve(rootItems.value)
    return
  }
  const data = node.data
  if (data.cycle) {
    resolve([])
    return
  }
  resolve(
    (nodes.value.get(data.id)?.dependencies ?? [])
      .filter((edge) => visibleIds.value.has(edge.id))
      .map((edge) => item(edge.id, data.path, edge.status))
  )
}
function selectPackage(data: TreeItem) {
  selectedId.value = data.id
  selectedKey.value = data.key
}
function rememberExpanded(data: TreeItem) {
  if (!search.value.trim()) expandedKeys.value.add(data.key)
}
function rememberCollapsed(data: TreeItem) {
  if (!search.value.trim()) expandedKeys.value.delete(data.key)
}
watch(
  signature,
  () => {
    if (!nodes.value.has(selectedId.value)) {
      selectedId.value = props.graph.roots[0] ?? props.graph.other_roots[0] ?? ''
      selectedKey.value = selectedId.value
    }
    if (!expandedKeys.value.size)
      expandedKeys.value = new Set([...props.graph.roots, ...props.graph.other_roots])
  },
  { immediate: true }
)
watch(search, () => {
  if (search.value.trim()) {
    selectedId.value = [...matches.value][0] ?? ''
    selectedKey.value = ''
  }
})
</script>

<style scoped>
.package-explorer-card {
  display: flex;
  flex-direction: column;
  padding: var(--nk-s-5);
  min-width: 0;
}

.package-explorer-card__header {
  padding-bottom: var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}

.package-explorer-card__header h3 {
  margin: 0;
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.package-explorer-card__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.package-explorer-empty {
  margin: var(--nk-s-3) 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

/* ── Flush two-pane split directly below divider (no nested rounded frame) ── */
.package-explorer {
  display: grid;
  grid-template-columns: minmax(220px, 38%) minmax(0, 1fr);
  min-width: 0;
}

.package-explorer-tree {
  min-width: 0;
  padding: var(--nk-s-4) var(--nk-s-4) 0 0;
  border-right: 1px solid var(--nk-line);
}

.package-explorer-tree :deep(.el-tree) {
  margin-top: var(--nk-s-3);
  max-height: 420px;
  overflow: auto;
  background: transparent;
  color: var(--nk-ink);
  --el-tree-node-hover-bg-color: var(--nk-primary-soft);
  --el-tree-text-color: var(--nk-ink);
  --el-tree-expand-icon-color: var(--nk-ink-3);
}

.package-explorer-tree :deep(.el-tree-node__content) {
  height: 34px;
  border-radius: var(--nk-r-row);
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.package-explorer-tree :deep(.el-tree--highlight-current .el-tree-node.is-current > .el-tree-node__content) {
  background: var(--nk-primary-soft);
}

.package-tree-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  width: 100%;
  padding-right: var(--nk-s-2);
  font-size: var(--nk-fs-sm);
}

.package-tree-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  color: var(--nk-ink);
}

.package-tree-row--selected .package-tree-name {
  color: var(--nk-primary-ink);
  font-weight: 500;
}

.package-tree-version,
.package-tree-note {
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  white-space: nowrap;
}

.package-tree-warning {
  color: var(--nk-warn);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  white-space: nowrap;
}

.package-tree-shared {
  margin-inline-start: auto;
  flex-shrink: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
  white-space: nowrap;
}

.package-tree-limit {
  margin: var(--nk-s-2) 0 0;
}

/* ── Right detail pane ── */
.package-explorer-details {
  padding: var(--nk-s-4) 0 0 var(--nk-s-5);
  min-width: 0;
}

.package-info-heading {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.package-info-heading h4 {
  margin: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-lg);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.package-info-version {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.package-info-version--missing {
  font-family: var(--nk-font);
  font-weight: 500;
  color: var(--nk-warn);
}

.package-info-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.package-info-dot--warn {
  background: var(--nk-dot-warn);
}

.package-info-summary {
  margin: var(--nk-s-2) 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  overflow-wrap: anywhere;
}

/* ── Hairline .nk-kv metadata table ── */
.package-info-kv {
  margin: var(--nk-s-3) 0 0;
  padding: 0;
  border-top: 1px solid var(--nk-line);
}

.package-info-kv__row {
  display: grid;
  grid-template-columns: minmax(90px, 130px) minmax(0, 1fr);
  gap: var(--nk-s-1) var(--nk-s-3);
  align-items: baseline;
  padding: var(--nk-s-2) 0;
  border-bottom: 1px solid var(--nk-line);
}

.package-info-kv__row dt {
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.package-info-kv__row dd {
  margin: 0;
  min-width: 0;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.package-info-kv__codes {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
}

.package-info-section {
  margin-top: var(--nk-s-4);
}

.package-info-section h5 {
  margin: 0 0 var(--nk-s-2);
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  font: var(--nk-type-group);
  letter-spacing: var(--nk-type-group-track);
  color: var(--nk-ink-2);
}

.package-info-count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-3);
}

.package-info-parents {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 6px;
  font-size: var(--nk-fs-sm);
}

.package-info-parent {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink);
}

.package-info-parent--direct {
  font-family: var(--nk-font);
  font-weight: 500;
  color: var(--nk-primary-ink);
}

.package-info-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.package-info-dependencies {
  padding: 0;
  margin: 0;
  list-style: none;
  border-top: 1px solid var(--nk-line);
}

.package-info-dependencies li {
  padding: var(--nk-s-2) 0;
  border-bottom: 1px solid var(--nk-line);
}

.package-info-dep-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--nk-s-2);
}

.package-info-dep-name {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.package-info-dep-ver {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.package-info-dep-warn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font: var(--nk-type-note);
  font-weight: 500;
  color: var(--nk-warn);
}

.package-info-dependencies code {
  display: block;
  margin-top: var(--nk-s-1);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

@media (max-width: 720px) {
  .package-explorer-card {
    padding: var(--nk-s-4);
  }

  .package-explorer {
    grid-template-columns: minmax(0, 1fr);
  }

  .package-explorer-tree {
    padding: var(--nk-s-3) 0 var(--nk-s-4);
    border-right: 0;
    border-bottom: 1px solid var(--nk-line);
  }

  .package-explorer-tree :deep(.el-tree) {
    max-height: 260px;
  }

  .package-explorer-details {
    padding: var(--nk-s-4) 0 0;
  }

  .package-info-kv__row {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .package-explorer-tree :deep(.el-tree-node__content) {
    transition: none;
  }
}
</style>
