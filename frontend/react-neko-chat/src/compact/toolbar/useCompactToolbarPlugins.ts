// 紧凑聊天条的 NekoPower 插件列表拉取、点击模式覆写、快捷动作触发与启停状态管理。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  enableNekoPowerMaster,
  fetchToolbarPlugins,
  isPluginAttentionStatus,
  isPluginRunningStatus,
  persistToolbarPluginOverrides,
  readStoredToolbarPluginOverrides,
  runToolbarPluginQuickAction,
  toggleToolbarPlugin,
  type EnableNekoPowerResult,
  type ToolbarPluginOverride,
  type ToolbarPluginSummary,
  type ToolbarPluginToggleResult,
  type ToolbarQuickActionRunResult,
} from './compactToolbarPlugins';
import { i18n } from '../../i18n';

export type CompactPluginFeedback = {
  tone: 'ok' | 'pending' | 'warn' | 'error';
  code?: string;
  message: string;
  timestamp: number;
};

type UseCompactToolbarPluginsOptions = {
  enabled: boolean;
  drawerOpen: boolean;
  editing: boolean;
  hasPinnedPlugins: boolean;
  lanlanName?: string;
};

const REFRESH_STALE_MS = 5000;
const FOCUS_REFRESH_COOLDOWN_MS = 1500;

function formatRunFailureFeedback(
  result: Extract<ToolbarQuickActionRunResult, { ok: false }>,
): CompactPluginFeedback {
  const timestamp = Date.now();
  switch (result.errorCode) {
    case 'nekopower_disabled':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginNekoPowerOff', 'NekoPower is turned off'),
        timestamp,
      };
    case 'plugin_not_running':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginNotRunning', 'This plugin is currently stopped'),
        timestamp,
      };
    case 'plugin_needs_attention':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginNeedsAttention', 'This plugin needs attention in the console'),
        timestamp,
      };
    case 'run_status_unknown':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginRunUnknown', 'Triggered, but final status could not be confirmed'),
        timestamp,
      };
    case 'entry_not_toolbar_eligible':
      return {
        tone: 'error',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginActionUnavailable', 'This action is no longer available from the toolbar'),
        timestamp,
      };
    default:
      return {
        tone: 'error',
        code: result.errorCode,
        message: result.message || i18n('chat.toolbarPluginRunFailed', 'Could not run this action'),
        timestamp,
      };
  }
}

function formatToggleFailureFeedback(
  result: Extract<ToolbarPluginToggleResult, { ok: false }>,
): CompactPluginFeedback {
  const timestamp = Date.now();
  switch (result.errorCode) {
    case 'nekopower_disabled':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginNekoPowerOff', 'NekoPower is turned off'),
        timestamp,
      };
    case 'plugin_needs_attention':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginNeedsAttention', 'This plugin needs attention in the console'),
        timestamp,
      };
    case 'PLUGIN_OPERATION_BUSY':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginBusy', 'This plugin is busy right now, try again in a moment'),
        timestamp,
      };
    case 'plugin_toggle_timeout':
      return {
        tone: 'warn',
        code: result.errorCode,
        message: i18n('chat.toolbarPluginToggleTimeout', 'Plugin switch timed out'),
        timestamp,
      };
    default:
      return {
        tone: 'error',
        code: result.errorCode,
        message: result.message || i18n('chat.toolbarPluginToggleFailed', 'Could not switch plugin state'),
        timestamp,
      };
  }
}

export function useCompactToolbarPlugins({
  enabled,
  drawerOpen,
  editing,
  hasPinnedPlugins,
  lanlanName: characterName,
}: UseCompactToolbarPluginsOptions) {
  const [plugins, setPlugins] = useState<ToolbarPluginSummary[]>([]);
  const [nekopowerEnabled, setNekopowerEnabled] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [overrides, setOverrides] = useState<Record<string, ToolbarPluginOverride>>(
    readStoredToolbarPluginOverrides,
  );
  const [busyPlugins, setBusyPlugins] = useState<ReadonlySet<string>>(() => new Set());
  const [busyEntries, setBusyEntries] = useState<ReadonlySet<string>>(() => new Set());
  const [enablingNekoPower, setEnablingNekoPower] = useState(false);
  const [feedbackByPlugin, setFeedbackByPlugin] = useState<Record<string, CompactPluginFeedback>>({});

  const abortRef = useRef<AbortController | null>(null);
  const catalogEpochRef = useRef(0);
  const lastFetchedAtRef = useRef(0);
  const loadedRef = useRef(false);
  loadedRef.current = loaded;
  const feedbackSeqRef = useRef(0);
  const feedbackSeqByPluginRef = useRef(new Map<string, number>());
  const busyPluginsRef = useRef(busyPlugins);
  busyPluginsRef.current = busyPlugins;
  const busyEntriesRef = useRef(busyEntries);
  busyEntriesRef.current = busyEntries;
  const enablingRef = useRef(enablingNekoPower);
  enablingRef.current = enablingNekoPower;
  const characterRef = useRef(characterName);
  const previousCharacterRef = useRef(characterName);
  characterRef.current = characterName;

  const writeFeedback = useCallback((pluginId: string, feedback: CompactPluginFeedback) => {
    if (characterRef.current !== characterName) return;
    const nextSeq = feedbackSeqRef.current + 1;
    feedbackSeqRef.current = nextSeq;
    feedbackSeqByPluginRef.current.set(pluginId, nextSeq);
    setFeedbackByPlugin(current => ({ ...current, [pluginId]: feedback }));
  }, [characterName]);

  const invalidateCatalog = useCallback(() => {
    catalogEpochRef.current += 1;
    lastFetchedAtRef.current = 0;
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
      setLoading(false);
    }
  }, []);

  const refreshPlugins = useCallback(async (options?: { force?: boolean; staleMs?: number }) => {
    const now = Date.now();
    const staleThreshold = options?.staleMs ?? REFRESH_STALE_MS;
    if (!options?.force && loadedRef.current && now - lastFetchedAtRef.current < staleThreshold) {
      return;
    }
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const requestEpoch = catalogEpochRef.current;
    const refreshStartedFeedbackSeq = feedbackSeqRef.current;
    setLoading(true);
    try {
      const response = await fetchToolbarPlugins({
        lanlanName: characterName,
        signal: controller.signal,
      });
      if (controller.signal.aborted || catalogEpochRef.current !== requestEpoch) return;
      if (response) {
        setPlugins(response.plugins);
        setNekopowerEnabled(response.nekopowerEnabled);
        setLoaded(true);
        lastFetchedAtRef.current = Date.now();
        // 按新目录状态协调请求开始前已存在的旧状态型提示，保留请求期间新写入的动作反馈与有效执行结果
        const statusById = new Map(response.plugins.map(item => [item.id, item.status]));
        setFeedbackByPlugin((current) => {
          let changed = false;
          const next: Record<string, CompactPluginFeedback> = {};
          for (const [id, fb] of Object.entries(current)) {
            const fbSeq = feedbackSeqByPluginRef.current.get(id) ?? 0;
            if (fbSeq > refreshStartedFeedbackSeq) {
              next[id] = fb;
              continue;
            }
            const latestStatus = statusById.get(id);
            const staleNekoPower = fb.code === 'nekopower_disabled' && response.nekopowerEnabled;
            const staleNotRunning = fb.code === 'plugin_not_running'
              && latestStatus !== undefined && isPluginRunningStatus(latestStatus);
            const staleAttention = fb.code === 'plugin_needs_attention'
              && latestStatus !== undefined && !isPluginAttentionStatus(latestStatus);
            if (staleNekoPower || staleNotRunning || staleAttention) {
              changed = true;
              continue;
            }
            next[id] = fb;
          }
          return changed ? next : current;
        });
      }
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setLoading(false);
      }
    }
  }, [characterName]);

  // An old character's toggle still changes the shared plugin host; reload through the active character.
  const refreshPluginsRef = useRef(refreshPlugins);
  refreshPluginsRef.current = refreshPlugins;

  const shouldLoad = enabled && (drawerOpen || hasPinnedPlugins);
  const shouldLoadRef = useRef(shouldLoad);
  shouldLoadRef.current = shouldLoad;
  useEffect(() => {
    const characterChanged = previousCharacterRef.current !== characterName;
    previousCharacterRef.current = characterName;
    if (characterChanged) {
      invalidateCatalog();
      // The previous character's enabled state and feedback must not carry over.
      setPlugins([]);
      setLoaded(false);
      setFeedbackByPlugin({});
      feedbackSeqByPluginRef.current.clear();
    }
    if (!shouldLoad) return;
    void refreshPlugins({ force: editing || characterChanged });
  }, [drawerOpen, editing, refreshPlugins, shouldLoad, characterName, invalidateCatalog]);

  // 即使抽屉收起期间也要记录 localechange / 插件状态变更导致的缓存失效，重新打开时立刻按新语言刷新（关闭期间不发请求）
  // 切回聊天窗（focus / visibilitychange）时按短冷却重拉一次，及时同步用户在独立插件控制台窗口做的启停变更
  useEffect(() => {
    if (!enabled) return undefined;
    const handleInvalidate = () => {
      invalidateCatalog();
      if (shouldLoadRef.current) {
        void refreshPlugins({ force: true });
      }
    };
    const handleReturnToWindow = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      if (!shouldLoadRef.current) {
        invalidateCatalog();
        return;
      }
      void refreshPlugins({ staleMs: FOCUS_REFRESH_COOLDOWN_MS });
    };
    const events = ['neko:plugin-status-changed', 'localechange'];
    events.forEach(name => window.addEventListener(name, handleInvalidate));
    window.addEventListener('focus', handleReturnToWindow);
    document.addEventListener('visibilitychange', handleReturnToWindow);
    return () => {
      events.forEach(name => window.removeEventListener(name, handleInvalidate));
      window.removeEventListener('focus', handleReturnToWindow);
      document.removeEventListener('visibilitychange', handleReturnToWindow);
    };
  }, [enabled, invalidateCatalog, refreshPlugins]);

  useEffect(() => () => {
    catalogEpochRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  const pluginsById = useMemo(
    () => new Map(plugins.map(plugin => [plugin.id, plugin])),
    [plugins],
  );

  const setOverride = useCallback((pluginId: string, override: ToolbarPluginOverride | null) => {
    setOverrides((current) => {
      const next = { ...current };
      if (!override || override.mode === 'auto') {
        delete next[pluginId];
      } else {
        next[pluginId] = override;
      }
      persistToolbarPluginOverrides(next);
      return next;
    });
  }, []);

  const clearFeedback = useCallback((pluginId: string) => {
    feedbackSeqByPluginRef.current.delete(pluginId);
    setFeedbackByPlugin((current) => {
      if (!(pluginId in current)) return current;
      const next = { ...current };
      delete next[pluginId];
      return next;
    });
  }, []);

  const runQuickAction = useCallback(async (
    pluginId: string,
    entryId: string,
  ): Promise<{ result: ToolbarQuickActionRunResult; feedback: CompactPluginFeedback }> => {
    const busyKey = `${pluginId}:${entryId}`;
    if (busyEntriesRef.current.has(busyKey)) {
      const feedback: CompactPluginFeedback = {
        tone: 'pending',
        code: 'already_running',
        message: i18n('chat.toolbarPluginBusy', 'This plugin is busy right now, try again in a moment'),
        timestamp: Date.now(),
      };
      return {
        result: { ok: false, statusCode: 409, errorCode: 'already_running', message: feedback.message },
        feedback,
      };
    }
    setBusyEntries((current) => {
      const next = new Set(current);
      next.add(busyKey);
      return next;
    });
    try {
      const result = await runToolbarPluginQuickAction(pluginId, entryId, { lanlanName: characterName });
      let feedback: CompactPluginFeedback;
      if (result.ok) {
        feedback = result.status === 'pending'
          ? {
            tone: 'pending',
            message: result.summary || i18n('chat.toolbarPluginRunPending', 'Running in the background'),
            timestamp: Date.now(),
          }
          : {
            tone: 'ok',
            message: result.summary || i18n('chat.toolbarPluginRunSucceeded', 'Done'),
            timestamp: Date.now(),
          };
      } else {
        if (result.errorCode === 'nekopower_disabled' && characterRef.current === characterName) {
          setNekopowerEnabled(false);
        }
        feedback = formatRunFailureFeedback(result);
      }
      writeFeedback(pluginId, feedback);
      return { result, feedback };
    } finally {
      setBusyEntries((current) => {
        if (!current.has(busyKey)) return current;
        const next = new Set(current);
        next.delete(busyKey);
        return next;
      });
    }
  }, [characterName, writeFeedback]);

  const togglePlugin = useCallback(async (
    pluginId: string,
    nextEnabled: boolean,
  ): Promise<{ result: ToolbarPluginToggleResult; feedback: CompactPluginFeedback }> => {
    if (busyPluginsRef.current.has(pluginId)) {
      const feedback: CompactPluginFeedback = {
        tone: 'warn',
        code: 'PLUGIN_OPERATION_BUSY',
        message: i18n('chat.toolbarPluginBusy', 'This plugin is busy right now, try again in a moment'),
        timestamp: Date.now(),
      };
      return {
        result: { ok: false, statusCode: 409, errorCode: 'PLUGIN_OPERATION_BUSY', message: feedback.message },
        feedback,
      };
    }
    setBusyPlugins((current) => {
      const next = new Set(current);
      next.add(pluginId);
      return next;
    });
    try {
      const result = await toggleToolbarPlugin(pluginId, nextEnabled, { lanlanName: characterName });
      let feedback: CompactPluginFeedback;
      if (result.ok) {
        if (characterRef.current === characterName) setPlugins(current => current.map(item => (
          item.id === pluginId ? { ...item, status: result.status } : item
        )));
        feedback = {
          tone: 'ok',
          message: result.enabled
            ? i18n('chat.toolbarPluginStarted', 'Started')
            : i18n('chat.toolbarPluginStopped', 'Stopped'),
          timestamp: Date.now(),
        };
        writeFeedback(pluginId, feedback);
        void refreshPluginsRef.current({ force: true });
      } else {
        if (result.errorCode === 'nekopower_disabled' && characterRef.current === characterName) {
          setNekopowerEnabled(false);
        }
        feedback = formatToggleFailureFeedback(result);
        writeFeedback(pluginId, feedback);
      }
      return { result, feedback };
    } finally {
      setBusyPlugins((current) => {
        if (!current.has(pluginId)) return current;
        const next = new Set(current);
        next.delete(pluginId);
        return next;
      });
    }
  }, [characterName, refreshPlugins, writeFeedback]);

  const enableNekoPower = useCallback(async (pluginId?: string): Promise<EnableNekoPowerResult> => {
    if (enablingRef.current) {
      return { ok: false, statusCode: 409, errorCode: 'already_enabling', message: '' };
    }
    setEnablingNekoPower(true);
    try {
      const result = await enableNekoPowerMaster({ lanlanName: characterName });
      if (characterRef.current !== characterName) return result;
      if (result.ok) {
        setNekopowerEnabled(true);
        setFeedbackByPlugin((current) => {
          const next: Record<string, CompactPluginFeedback> = {};
          for (const [id, fb] of Object.entries(current)) {
            if (fb.code !== 'nekopower_disabled') next[id] = fb;
          }
          return next;
        });
        await refreshPlugins({ force: true });
      } else if (pluginId) {
        // 写入可见错误反馈，同时保持 nekopowerEnabled 为 false 以便按钮继续支持重试
        writeFeedback(pluginId, {
          tone: 'error',
          code: 'nekopower_disabled',
          message: result.message || i18n('chat.toolbarPluginToggleFailed', 'Could not switch plugin state'),
          timestamp: Date.now(),
        });
      }
      return result;
    } finally {
      setEnablingNekoPower(false);
    }
  }, [characterName, refreshPlugins, writeFeedback]);

  return {
    plugins,
    pluginsById,
    nekopowerEnabled,
    loaded,
    loading,
    overrides,
    busyPlugins,
    busyEntries,
    enablingNekoPower,
    feedbackByPlugin,
    setOverride,
    clearFeedback,
    refreshPlugins,
    runQuickAction,
    togglePlugin,
    enableNekoPower,
  };
}
