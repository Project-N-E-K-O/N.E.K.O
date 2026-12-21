import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { CompactYarnFold } from './compactYarnFold';
import type { ChatWindowSchemaProps } from '../../message-schema';

type CompactYarnFoldOptions = {
  chatSurfaceMode: ChatWindowSchemaProps['chatSurfaceMode'];
  compactMinimizeCancelSeq: number;
  onCompactMinimizeRequest?: () => boolean | void;
  onCompactUnfoldPainted?: () => void;
  compactUnfoldFrom: ChatWindowSchemaProps['compactUnfoldFrom'];
  compactInputShellRef: React.RefObject<HTMLDivElement>;
  compactInputToolToggleRef: React.RefObject<HTMLButtonElement>;
  compactFrameRef: React.RefObject<HTMLDivElement>;
  openCompactExportHistory: (options?: { persist?: boolean }) => void;
};

export function useCompactYarnFold({
  chatSurfaceMode,
  compactMinimizeCancelSeq,
  onCompactMinimizeRequest,
  onCompactUnfoldPainted,
  compactUnfoldFrom,
  compactInputShellRef,
  compactInputToolToggleRef,
  compactFrameRef,
  openCompactExportHistory,
}: CompactYarnFoldOptions) {
  // 条和毛线球之间的收起 / 展开（拉线头，见 compactYarnFold.ts）。compactCollapsing = 条里的字、把手、
  // 小麦克风这些正藏着（往小球收的一路，和从小球放线还没放到头的一路）；历史把手按它淡出（#2）。
  // 玻璃、线、圈、球的每一帧由控制器直接写 DOM，不经 React 渲染。
  const [compactCollapsing, setCompactCollapsing] = useState(false);
  // 与 compactCollapsing 同步写入的 ref：useLayoutEffect 里 beginUnfold({ hold: true }) 虽会调
  // setCompactCollapsing(true)，但首帧渲染已排队的被动 useEffect 闭包里 compactCollapsing 仍为 false；
  // 用 ref 拦住该首帧被动 effect，避免毛线球定格在 m=1 期间提前把历史区弹开。
  const compactContentHiddenRef = useRef(false);
  const compactBallRef = useRef<HTMLButtonElement | null>(null);
  const compactBallIconRef = useRef<HTMLSpanElement | null>(null);
  const compactYarnUnderRef = useRef<SVGSVGElement | null>(null);
  const compactYarnTailRef = useRef<SVGSVGElement | null>(null);
  const compactBallHoveredRef = useRef(false);
  const onCompactMinimizeRequestRef = useRef(onCompactMinimizeRequest);
  onCompactMinimizeRequestRef.current = onCompactMinimizeRequest;
  const onCompactUnfoldPaintedRef = useRef(onCompactUnfoldPainted);
  onCompactUnfoldPaintedRef.current = onCompactUnfoldPainted;
  const compactYarnFoldRef = useRef<CompactYarnFold | null>(null);
  if (!compactYarnFoldRef.current) {
    compactYarnFoldRef.current = new CompactYarnFold({
      getElements: () => {
        const shell = compactInputShellRef.current;
        const frame = compactFrameRef.current;
        const ball = compactBallRef.current;
        const icon = compactBallIconRef.current;
        const under = compactYarnUnderRef.current;
        const tail = compactYarnTailRef.current;
        if (!shell || !frame || !ball || !icon || !under || !tail) return null;
        return { shell, frame, ball, icon, under, tail, orb: compactInputToolToggleRef.current };
      },
      desktop: () => typeof document !== 'undefined' && !!document.body?.classList.contains('electron-chat-window'),
      onFolded: () => {
        const request = onCompactMinimizeRequestRef.current;
        if (!request) return false;
        return request() !== false;
      },
      onContentHidden: (hidden) => {
        compactContentHiddenRef.current = hidden;
        setCompactCollapsing(hidden);
      },
      onUnfoldPainted: () => onCompactUnfoldPaintedRef.current?.(),
      onRollingChange: (phase) => {
        if (typeof window === 'undefined') return;
        window.dispatchEvent(new CustomEvent('neko:compact-yarn-fold-state', {
          detail: { phase },
        }));
        if (phase === 'idle') {
          window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
        }
      },
    });
  }
  const compactYarnFold = compactYarnFoldRef.current;
  const compactUnfoldHoldFallbackTimerRef = useRef<number | null>(null);
  const clearCompactUnfoldHoldFallbackTimer = useCallback(() => {
    if (compactUnfoldHoldFallbackTimerRef.current !== null) {
      window.clearTimeout(compactUnfoldHoldFallbackTimerRef.current);
      compactUnfoldHoldFallbackTimerRef.current = null;
    }
  }, []);
  useEffect(() => {
    compactYarnFold.attach();
    return () => {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.dispose();
    };
  }, [compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
  useEffect(() => {
    // 关窗时宿主只藏起聊天窗、不卸 React：收到一半的条不能留到下次打开
    const onClosed = () => {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.reset();
    };
    const onUnfoldResnap = () => compactYarnFold.resnapHeldUnfold();
    const onUnfoldRelease = () => {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.releaseHeldUnfold();
    };
    const onCollapseHandoffState = (event: Event) => {
      const detail = (event as CustomEvent<{ pending?: boolean; reset?: boolean }>).detail;
      if (detail?.reset === true) {
        clearCompactUnfoldHoldFallbackTimer();
        compactYarnFold.reset();
        return;
      }
      compactYarnFold.setCollapseHandoffPending(detail?.pending === true);
    };
    window.addEventListener('react-chat-window:closed', onClosed);
    window.addEventListener('neko:compact-yarn-unfold-resnap', onUnfoldResnap);
    window.addEventListener('neko:compact-yarn-unfold-release', onUnfoldRelease);
    window.addEventListener('neko:compact-yarn-collapse-handoff-state', onCollapseHandoffState);
    return () => {
      window.removeEventListener('react-chat-window:closed', onClosed);
      window.removeEventListener('neko:compact-yarn-unfold-resnap', onUnfoldResnap);
      window.removeEventListener('neko:compact-yarn-unfold-release', onUnfoldRelease);
      window.removeEventListener('neko:compact-yarn-collapse-handoff-state', onCollapseHandoffState);
    };
  }, [compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
  const prevChatSurfaceModeRef = useRef(chatSurfaceMode);
  // 折叠时若历史区是开的，记下「恢复后应重新打开历史区」。配合 closeCompactExportHistory
  // ({persist:false})：折叠只播收回动画、不写偏好，恢复（minimized→compact）时据此重开。
  const compactHistoryReopenAfterRestoreRef = useRef(false);
  // host 折叠取消序号上次值，用于检测「取消」事件（见下方 useLayoutEffect）。
  const prevCompactMinimizeCancelSeqRef = useRef(compactMinimizeCancelSeq);

  // 从小球展开（minimized → compact）：条从小球的样子开始放线。用 useLayoutEffect：第一帧绘制前就摆成小球的样子，
  // 不会先闪一下整条。宿主在换回条之前把小球钉在原地（compactUnfoldFrom），条画好第一帧后回调它拿掉。
  // 离开 compact（收成了小球、切到 full、关窗）时把控制器复位，什么都不留。
  useLayoutEffect(() => {
    const prev = prevChatSurfaceModeRef.current;
    prevChatSurfaceModeRef.current = chatSurfaceMode;
    const desktopHandoff = typeof window !== 'undefined'
      ? (window as unknown as {
          __nekoDesktopCompactBallHandoff?: { shouldHoldUnfold?: () => boolean };
        }).__nekoDesktopCompactBallHandoff
      : null;
    const holdUnfold = chatSurfaceMode === 'compact' && prev === 'minimized'
      && !!desktopHandoff?.shouldHoldUnfold?.();
    // 重新进入 compact（从 minimized 或 full）时消费历史区重开请求（折叠时 persist:false 记下的）。
    // 不限于 minimized→compact——经公开 setChatSurfaceMode 的 minimized→full→compact 间接恢复也要重开，
    // 否则历史区该开没开、而偏好其实仍是开（Codex P2）。ref 仅在「带历史区折叠」时置位，无请求不触发。
    // 注意用 prev!=='compact' 而非裸 mode==='compact'：折叠点击当帧 mode 仍是 compact，裸判会立即把刚
    // 关掉的历史区又开回来。桌面端 holdUnfold 交接期间留待放线到 openM（compactCollapsing 转 false）再打开，
    // 避免隐藏窗口稳帧阶段历史区提前弹入。
    if (chatSurfaceMode === 'compact' && prev !== 'compact'
      && !holdUnfold
      && compactHistoryReopenAfterRestoreRef.current) {
      compactHistoryReopenAfterRestoreRef.current = false;
      openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
    }
    if (chatSurfaceMode !== 'compact') {
      clearCompactUnfoldHoldFallbackTimer();
      compactYarnFold.reset();
      return;
    }
    if (prev === 'minimized') {
      clearCompactUnfoldHoldFallbackTimer();
      if (holdUnfold) {
        compactYarnFold.beginUnfold(
          compactUnfoldFrom ? [compactUnfoldFrom.x, compactUnfoldFrom.y] : null,
          { hold: true },
        );
        compactUnfoldHoldFallbackTimerRef.current = window.setTimeout(() => {
          compactUnfoldHoldFallbackTimerRef.current = null;
          compactYarnFold.releaseHeldUnfold();
        }, 650);
      } else {
        compactYarnFold.beginUnfold(compactUnfoldFrom ? [compactUnfoldFrom.x, compactUnfoldFrom.y] : null);
      }
    }
    // compactUnfoldFrom 只在模式变化的这一刻读：它跟着同一次渲染进来
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatSurfaceMode, openCompactExportHistory, compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);
  // 往小球收到一半又点回来（条没收成小球），或桌面端 holdUnfold 放线到 openM 后：折叠时临时关掉的历史区照旧开回来
  useEffect(() => {
    if (
      compactCollapsing
      || compactContentHiddenRef.current
      || chatSurfaceMode !== 'compact'
      || !compactHistoryReopenAfterRestoreRef.current
    ) return;
    compactHistoryReopenAfterRestoreRef.current = false;
    openCompactExportHistory({ persist: false });
  }, [compactCollapsing, chatSurfaceMode, openCompactExportHistory]);
  // 收成小球（mode→minimized）后复位 compactCollapsing：此刻条已随 isCompactSurface 卸载，只为下次恢复干净。
  useEffect(() => {
    if (chatSurfaceMode === 'minimized' && compactCollapsing) {
      compactContentHiddenRef.current = false;
      setCompactCollapsing(false);
    }
  }, [chatSurfaceMode, compactCollapsing]);
  // host 折叠取消序号变化 = 宿主取消了一次收起（如关窗）。host 关窗只隐藏 overlay、React 树与 state 存活；
  // 重开时该 prop 携新值到达：条回到展开的样子，并恢复折叠时临时关掉的历史区（Codex P2）。
  useLayoutEffect(() => {
    if (compactMinimizeCancelSeq === prevCompactMinimizeCancelSeqRef.current) return;
    prevCompactMinimizeCancelSeqRef.current = compactMinimizeCancelSeq;
    clearCompactUnfoldHoldFallbackTimer();
    compactYarnFold.reset();
    compactContentHiddenRef.current = false;
    setCompactCollapsing(false);
    if (compactHistoryReopenAfterRestoreRef.current) {
      compactHistoryReopenAfterRestoreRef.current = false;
      openCompactExportHistory({ persist: false }); // restore 重开不持久化：manual-open OPEN_KEY 本就 true（幂等），教程临时展开不变成偏好
    }
  }, [compactMinimizeCancelSeq, openCompactExportHistory, compactYarnFold, clearCompactUnfoldHoldFallbackTimer]);

  return {
    compactCollapsing,
    compactContentHiddenRef,
    compactBallRef,
    compactBallIconRef,
    compactYarnUnderRef,
    compactYarnTailRef,
    compactBallHoveredRef,
    compactYarnFoldRef,
    compactYarnFold,
    compactHistoryReopenAfterRestoreRef,
  };
}
