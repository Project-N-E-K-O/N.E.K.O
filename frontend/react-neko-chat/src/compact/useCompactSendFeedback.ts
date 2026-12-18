import { useState, useEffect, useRef, useCallback } from 'react';
import { readCompactMotionMs } from '../compactMotion';
import { getCompactPreviewTurnKey, type CompactMessagePreview } from './message-preview';
import type { CompactCaption } from './useCompactCaption';

// 发出去以后等她回话：三个点最多挂这么久（她一直不回就回到空着的样子）
const COMPACT_AWAITING_REPLY_MAX_MS = 60000;

type CompactSendFeedbackOptions = {
  composerHidden: boolean;
  catLocalTextOnly: boolean;
  theaterActive: boolean;
  compactAssistantStreamingGap: CompactCaption['compactAssistantStreamingGap'];
  isCompactSurface: boolean;
  compactMessagePreview: CompactMessagePreview | null;
  compactPreviewDisplayText: string;
  guardCompactPointerHard: () => void;
};

export function useCompactSendFeedback({
  composerHidden,
  catLocalTextOnly,
  theaterActive,
  compactAssistantStreamingGap,
  isCompactSurface,
  compactMessagePreview,
  compactPreviewDisplayText,
  guardCompactPointerHard,
}: CompactSendFeedbackOptions) {
  // 发送那一下：肉垫抬起来再踩下去，踩完圆钮才退回加号
  const [compactSendStamping, setCompactSendStamping] = useState(false);
  const compactSendStampTimerRef = useRef<number | null>(null);
  const [compactSendStampSeq, setCompactSendStampSeq] = useState(0);

  // 等她回复：发出去时记下当时条上是哪一轮（baselineTurn）。
  // settled：等不到了（超时、这一轮她没出声就结束）——三个点收掉，但发送前那一轮的旧话照样不回来，换了新的一轮才清掉。
  // id：这一次发送的编号，标「已停」时跟着保留，宿主晚到的发送结果按它认是不是同一次
  const [compactAwaitingReply, setCompactAwaitingReply] = useState<{ id: number; baselineTurn: string; since: number; settled?: boolean; watch?: boolean } | null>(null);
  const compactAwaitingReplySeqRef = useRef(0);
  useEffect(() => {
    // Only an unpaired watch request ends at the setup panel instead of opening a turn.
    const settleWatch = () => setCompactAwaitingReply(current => current?.watch ? null : current);
    window.addEventListener('neko:browser-pairing-prompt', settleWatch);
    return () => window.removeEventListener('neko:browser-pairing-prompt', settleWatch);
  }, []);
  // 等不到她回了，条上还是发送前那一轮：旧话不回来，显示平时没话时的提示
  const compactSpeechHidesOldTurn = !!compactAwaitingReply?.settled
    && getCompactPreviewTurnKey(compactMessagePreview) === compactAwaitingReply.baselineTurn;

  // ── 发送：肉垫抬起来再踩下去（样式库的踩爪印变量），踩完圆钮才退回加号 ──
  const [compactSendSettled, setCompactSendSettled] = useState(false);
  const compactSendPointerLockUntilRef = useRef(0);
  const startCompactSendStamp = useCallback(() => {
    const pawMs = readCompactMotionMs('--nk-t-paw', 480);
    if (pawMs <= 0) return;
    if (compactSendStampTimerRef.current !== null) window.clearTimeout(compactSendStampTimerRef.current);
    setCompactSendSettled(false);
    setCompactSendStamping(true);
    setCompactSendStampSeq(seq => seq + 1);
    const totalMs = Math.max(pawMs * 1.5, (pawMs * 1.2) + readCompactMotionMs('--nk-t-paw-press', 260)) + 40;
    compactSendPointerLockUntilRef.current = Date.now() + totalMs;
    compactSendStampTimerRef.current = window.setTimeout(() => {
      compactSendStampTimerRef.current = null;
      setCompactSendStamping(false);
      setCompactSendSettled(true);
    }, totalMs);
  }, []);
  useEffect(() => () => {
    if (compactSendStampTimerRef.current !== null) window.clearTimeout(compactSendStampTimerRef.current);
  }, []);

  // ── 发出去以后：你的字往上淡出，她这一行直接出三个点（她上一句不回来），然后她的回复逐字出现 ──
  // （等她回复的状态 compactAwaitingReply 在前面、回复尾巴那里就要用）
  const [compactAfterSend, setCompactAfterSend] = useState(false);
  const compactAfterSendTimerRef = useRef<number | null>(null);
  // awaitReply: false 的（比如小游戏邀请的接受、拒绝）不是发出一句话：只挡误触，不出三个点等她回
  const noteCompactSubmit = useCallback((options?: { stamp?: boolean; awaitReply?: boolean; hostResult?: unknown; watch?: boolean }) => {
    if (!isCompactSurface) return;
    guardCompactPointerHard();
    if (options?.stamp) startCompactSendStamp();
    if (options?.awaitReply === false) return;
    if (theaterActive || catLocalTextOnly || composerHidden) return;
    // 宿主说没发出去（图片处理失败、会话没起来等）就不等她回；宿主异步才知道结果的，先亮三个点，结果是没发出去再收掉这一次的
    const hostResult = options?.hostResult;
    if (hostResult === false) return;
    compactAwaitingReplySeqRef.current += 1;
    const awaiting = {
      id: compactAwaitingReplySeqRef.current,
      baselineTurn: getCompactPreviewTurnKey(compactMessagePreview),
      since: Date.now(),
      watch: options?.watch,
    };
    setCompactAwaitingReply(awaiting);
    if (hostResult && typeof (hostResult as PromiseLike<unknown>).then === 'function') {
      // 已经等到超时（标了「已停」）也认：同一次发送没发出去，旧话回来；更新的发送不动
      const dropIfStillThisSend = () => setCompactAwaitingReply(current => (current?.id === awaiting.id ? null : current));
      (hostResult as PromiseLike<unknown>).then(sent => {
        if (sent === false) dropIfStillThisSend();
      }, dropIfStillThisSend);
    }
    setCompactAfterSend(true);
    if (compactAfterSendTimerRef.current !== null) window.clearTimeout(compactAfterSendTimerRef.current);
    compactAfterSendTimerRef.current = window.setTimeout(() => {
      compactAfterSendTimerRef.current = null;
      setCompactAfterSend(false);
    }, Math.round(readCompactMotionMs('--nk-t-base', 360) * 0.75));
  }, [
    catLocalTextOnly,
    compactMessagePreview?.turnStartId,
    composerHidden,
    guardCompactPointerHard,
    isCompactSurface,
    startCompactSendStamp,
    theaterActive,
  ]);
  useEffect(() => () => {
    if (compactAfterSendTimerRef.current !== null) window.clearTimeout(compactAfterSendTimerRef.current);
  }, []);
  // 她开口了（新的一轮有字了）就不再是三个点；已经停了的等待，换了新的一轮就不用再藏旧话
  useEffect(() => {
    if (!compactAwaitingReply || !compactMessagePreview) return;
    if (getCompactPreviewTurnKey(compactMessagePreview) === compactAwaitingReply.baselineTurn) return;
    if (!compactAwaitingReply.settled) {
      if (!compactPreviewDisplayText) return;
      if (!compactMessagePreview.isStreaming && !compactMessagePreview.isRichCompanion) return;
    }
    setCompactAwaitingReply(null);
  }, [
    compactAwaitingReply,
    compactMessagePreview,
    compactPreviewDisplayText,
  ]);
  // 这一轮她没出声就结束了（或者一直不回）：三个点收掉，旧话不回来
  const settleCompactAwaitingReply = (current: typeof compactAwaitingReply) => (
    current && !current.settled ? { ...current, settled: true } : current
  );
  useEffect(() => {
    if (!compactAssistantStreamingGap?.turnEnded) return;
    const endedTurn = compactAssistantStreamingGap.turnId;
    // 结束的是发送前那一轮（她还没说完你就发了）：还在等新的一轮，三个点不收
    setCompactAwaitingReply(current => (
      current && current.baselineTurn && current.baselineTurn === endedTurn ? current : settleCompactAwaitingReply(current)
    ));
  }, [compactAssistantStreamingGap]);
  useEffect(() => {
    if (!compactAwaitingReply || compactAwaitingReply.settled) return undefined;
    const timer = window.setTimeout(() => setCompactAwaitingReply(settleCompactAwaitingReply), COMPACT_AWAITING_REPLY_MAX_MS);
    return () => window.clearTimeout(timer);
  }, [compactAwaitingReply]);
  useEffect(() => {
    if (theaterActive || catLocalTextOnly || composerHidden || !isCompactSurface) setCompactAwaitingReply(null);
  }, [catLocalTextOnly, composerHidden, isCompactSurface, theaterActive]);

  // ── 中间那一行：你在写显示你写的，没在写显示她说的 ──────────────────────
  const compactSpeechDots = !!compactAwaitingReply && !compactAwaitingReply.settled && !compactAfterSend;

  return {
    compactSendStamping,
    compactSendStampSeq,
    compactAwaitingReply,
    compactSpeechHidesOldTurn,
    noteCompactSubmit,
    compactSendSettled,
    setCompactSendSettled,
    compactSendPointerLockUntilRef,
    compactAfterSend,
    compactSpeechDots,
  };
}

export type CompactSendFeedback = ReturnType<typeof useCompactSendFeedback>;
