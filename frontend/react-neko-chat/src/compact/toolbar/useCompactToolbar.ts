// compact 聊天条摆着哪几个按钮：读、存、自制道具删了以后清掉、引导期间临时补几个。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { AvatarToolEditorResultMessage } from '../../avatar-tools/manager/AvatarToolItemManager';
import { forgetPersistedAvatarToolId, isAvatarToolId, isLocalAvatarToolId, type AvatarToolId } from '../../avatar-tools/selection';
import { probeLocalAvatarTool, useAvatarToolSlotReconciliation } from '../../avatar-tools/useAvatarToolSlotReconciliation';
import type { LocalAvatarToolCatalog } from '../../avatar-tools/useLocalAvatarToolCatalog';
import {
  applyCompactToolbarGuide,
  COMPACT_TOOLBAR_MAX_ITEMS,
  COMPACT_TOOLBAR_STORAGE_KEY,
  COMPACT_TOOLBAR_TOOL_IDS,
  getInitialCompactToolbarIds,
  isCompactPluginItemId,
  isCompactToolbarToolId,
  makeCompactPluginItemId,
  mergeHiddenCompactToolbarIds,
  parseCompactPluginId,
  persistCompactToolbarIds,
  readStoredCompactToolbarIds,
  sortCompactToolbarCandidates,
  type CompactToolbarGuide,
  type CompactToolbarItemId,
} from './compactToolbarItems';

type CompactToolbarOptions = {
  catalog: LocalAvatarToolCatalog;
  pluginIds?: ReadonlyArray<string>;
  translateEnabled: boolean;
  activeToolId: AvatarToolId | null;
  clearActiveTool(): void;
  managerOpen: boolean;
  // 条现在放得下几个（两排）
  visibleLimit: number;
};

const EMPTY_PLUGIN_IDS: ReadonlyArray<string> = [];

export function useCompactToolbar({
  catalog,
  pluginIds = EMPTY_PLUGIN_IDS,
  translateEnabled,
  activeToolId,
  clearActiveTool,
  managerOpen,
  visibleLimit,
}: CompactToolbarOptions) {
  // null = 用户还没自己摆过：每次按默认算，不写盘。以后默认换了，没摆过的人跟着换
  const [stored, setStored] = useState<CompactToolbarItemId[] | null>(readStoredCompactToolbarIds);
  const [initial, setInitial] = useState<CompactToolbarItemId[]>(getInitialCompactToolbarIds);
  // 没摆过、翻译又开着的（改版前打开过）：把翻译也摆上，免得关不掉。
  // 翻译开没开可能要晚一点才知道；这一次打开里见过它开着就一直摆着，在手底下关掉时那颗不会跟着没了
  const [translateSeen, setTranslateSeen] = useState(translateEnabled);
  if (translateEnabled && !translateSeen) setTranslateSeen(true);
  const ids = useMemo<CompactToolbarItemId[]>(() => {
    if (stored) return stored;
    return (translateSeen || translateEnabled) && !initial.includes('translate') ? [...initial, 'translate'] : initial;
  }, [initial, stored, translateEnabled, translateSeen]);

  const { registry } = catalog;
  const availablePluginSet = useMemo(() => new Set(pluginIds), [pluginIds]);
  const isAvailable = useCallback((id: CompactToolbarItemId) => {
    if (isCompactToolbarToolId(id)) return true;
    if (isCompactPluginItemId(id)) {
      const pluginId = parseCompactPluginId(id);
      return pluginId !== null && availablePluginSet.has(pluginId);
    }
    return registry.has(id);
  }, [availablePluginSet, registry]);
  const ownIds = useMemo(
    () => ids.filter(isAvailable).slice(0, COMPACT_TOOLBAR_MAX_ITEMS),
    [ids, isAvailable],
  );
  const hasPinnedPlugins = useMemo(() => ids.some(isCompactPluginItemId), [ids]);

  const [guide, setGuide] = useState<CompactToolbarGuide | null>(null);
  const visibleIds = useMemo(
    () => (guide ? applyCompactToolbarGuide(ownIds, guide, visibleLimit) : ownIds),
    [guide, ownIds, visibleLimit],
  );
  const candidateIds = useMemo(() => sortCompactToolbarCandidates([
    ...COMPACT_TOOLBAR_TOOL_IDS,
    ...registry.items.map(item => item.id),
    ...pluginIds.map(makeCompactPluginItemId),
  ].filter(id => !ownIds.includes(id))), [ownIds, pluginIds, registry]);

  const change = useCallback((nextVisible: ReadonlyArray<CompactToolbarItemId>) => {
    const next = mergeHiddenCompactToolbarIds(nextVisible, ids, ownIds);
    setStored(next);
    persistCompactToolbarIds(next);
  }, [ids, ownIds]);

  // 自制道具确定删掉了：从清单里摘掉这一个。没摆过的人那几个是从以前的快捷道具来的，那边也摘掉，免得每次都去核对
  const forget = useCallback((toolIds: ReadonlyArray<AvatarToolId>) => {
    const gone = new Set<CompactToolbarItemId>(toolIds);
    setStored((current) => {
      if (!current) return current;
      const next = current.filter(id => !gone.has(id));
      if (next.length === current.length) return current;
      if (next.length === 0) {
        try {
          window.localStorage?.removeItem(COMPACT_TOOLBAR_STORAGE_KEY);
        } catch {
          // 存不了就只改这一次打开里的
        }
        return null;
      }
      persistCompactToolbarIds(next);
      return next;
    });
    setInitial(current => (current.some(id => gone.has(id)) ? current.filter(id => !gone.has(id)) : current));
    toolIds.forEach(id => forgetPersistedAvatarToolId(id, 'compact'));
    if (activeToolId && gone.has(activeToolId)) clearActiveTool();
  }, [activeToolId, clearActiveTool]);
  const forgetRef = useRef(forget);
  forgetRef.current = forget;

  // 编辑器窗口发来的消息只是提示：删除要能独立证实（详情接口明确回 tool_not_found）才动清单
  const applyEditorResult = useCallback((result: AvatarToolEditorResultMessage) => {
    if (result.action !== 'deleted' || !result.toolId || !isLocalAvatarToolId(result.toolId)) return;
    const toolId = result.toolId;
    void probeLocalAvatarTool(toolId).then((status) => {
      if (status === 'deleted') forgetRef.current([toolId]);
    });
  }, []);
  const removeLocalTool = catalog.remove;
  const deleteLocalTool = useCallback(async (toolId: `local-${string}`, baseRevision?: string) => {
    await removeLocalTool(toolId, baseRevision);
    forgetRef.current([toolId]);
  }, [removeLocalTool]);

  const propIds = useMemo(() => ids.filter(isAvatarToolId), [ids]);
  const handleConfirmedDeleted = useCallback(
    (toolIds: ReadonlyArray<`local-${string}`>) => forgetRef.current(toolIds),
    [],
  );
  useAvatarToolSlotReconciliation({
    activeToolIds: propIds,
    authoritativeItems: catalog.items,
    authoritativeLoaded: catalog.authoritativeLoaded,
    onConfirmedDeleted: handleConfirmedDeleted,
  });

  const refreshCatalog = catalog.refresh;
  useEffect(() => {
    if (managerOpen) refreshCatalog().catch(() => undefined);
  }, [managerOpen, refreshCatalog]);

  // 拿在手上的道具不在这一串里了（拿掉了、删了）：放下
  useEffect(() => {
    if (activeToolId && !visibleIds.includes(activeToolId)) clearActiveTool();
  }, [activeToolId, clearActiveTool, visibleIds]);

  return {
    ids: visibleIds,
    candidateIds,
    hasPinnedPlugins,
    guideActive: guide !== null,
    setGuide,
    change,
    applyEditorResult,
    deleteLocalTool,
  };
}
