import { createContext, useContext, useMemo, useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { i18n } from '../i18n';
import type { ChatMessage, ComposerSubmitPayload, GalgameOption } from '../message-schema';
import type { CompactHistory } from '../compact/history/useCompactHistory';
import type { CompactToolbarItemId } from '../compact/toolbar/compactToolbarItems';

// The regular store and draft stay mounted and continue to receive real updates.
// The practice surface gets only these text nodes and local callbacks.
export const PracticeRoot = createContext<HTMLElement | null>(null);
type Tool = 'lollipop' | 'fist';
type Line = { role: 'user' | 'assistant'; text: string; time?: string };
type Choice = { id: string; text: string };
type Step = {
  runId: string; stepId: string; action: string;
  messages?: Line[]; choices?: Choice[]; draft?: string; expected?: string; fixedDraft?: boolean;
};
type Reply = { method?: string; choiceId?: string; matched?: boolean };
type Session = {
  root: HTMLElement; step: Step; done: (result: Reply) => void; cue: string;
  lines: Line[]; draft: string; tool: Tool | null; released: string;
  drawer: boolean; history: boolean; selected: Set<string>; controls: boolean;
  preview: boolean; choices: boolean; complete: boolean;
  restoreCompactFocus?: () => void;
};
let current: Session | null = null;
const listeners = new Set<() => void>();
function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}
function publish(next: Session | null) {
  current = next;
  for (const fn of listeners) fn();
}

function change(s: Session, patch: Partial<Session>, result?: Reply) {
  if (!current || current.step !== s.step) return;
  const acknowledge = !!result && !current.complete;
  publish({ ...current, ...patch, complete: current.complete || acknowledge });
  if (acknowledge) queueMicrotask(() => {
    if (current?.step === s.step) s.done(result);
  });
}

// The keyed practice input deliberately has a separate undo and IME history.
// Save only selection offsets; React retains the ordinary draft itself.
function rememberCompactFocus(root: HTMLElement) {
  const selector = '.compact-chat-surface-shell textarea.composer-input';
  const input = root.querySelector<HTMLTextAreaElement>(selector);
  if (!input || input !== document.activeElement) return;
  const { selectionStart, selectionEnd, selectionDirection, scrollTop } = input;
  return () => {
    if (!root.isConnected || root.closest('[hidden], [inert]')) return;
    const next = root.querySelector<HTMLTextAreaElement>(selector);
    if (!next || next.disabled || next.readOnly || next.closest('[data-theater-active="true"]')) return;
    if (document.activeElement !== document.body && !root.contains(document.activeElement)) return;
    next.focus({ preventScroll: true });
    next.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
    next.scrollTop = scrollTop;
  };
}

// The existing lesson places its ring over the mouth or forehead before asking
// for the prop back. Only fold when the actual target would click this history.
function historyCoversPropTarget(root: HTMLElement) {
  const ring = document.querySelector('.yui15-d01-ring:not([hidden])')?.getBoundingClientRect();
  if (!ring?.width || !ring.height) return false;
  const target = document.elementFromPoint(ring.left + ring.width / 2, ring.top + ring.height / 2);
  return !!target && root.contains(target) && !!target.closest('.compact-export-history-anchor');
}

export function openPractice(root: HTMLElement, step: Step, done: Session['done']) {
  if (root.id !== 'react-chat-window-root' || !root.isConnected ||
    current && (current.root !== root || current.step.runId !== step.runId)) return false;
  const previous = current;
  const { action } = step;
  const tool = action === 'drop' ? previous?.tool ?? null : null;
  const released = previous?.released ?? '';
  if (action === 'drop' && !tool && !released) return false;
  const lines = step.messages ?? previous?.lines ?? [];
  if (!lines.length && ['history', 'fold', 'export'].includes(action)) return false;
  const inTools = ['tools', 'lollipop', 'paw', 'drop'].includes(action);
  const history = inTools ? !!previous?.history && !(action === 'drop' && historyCoversPropTarget(root))
    : action !== 'history' && lines.length > 0;
  const s: Session = {
    root, step, done, tool, lines, history, cue: '',
    restoreCompactFocus: previous ? previous.restoreCompactFocus : rememberCompactFocus(root),
    draft: step.draft ?? '', complete: false, released: '',
    drawer: ['lollipop', 'paw', 'drop', 'inspiration', 'export'].includes(action),
    choices: action === 'choice',
    controls: false, selected: new Set(), preview: false,
  };
  flushSync(() => publish(s));
  if (action === 'drop' && released) change(s, {}, {method: released});
  return true;
}
// A late subtitle must never attach to another exercise. A cue only
// decorates this surface, even after the current action was acknowledged.
export function setPracticeCue(root: HTMLElement, cue: {runId: string; stepId: string; text: string}) {
  const s = current;
  if (!s || s.root !== root || !root.isConnected || !cue ||
      !cue.runId || !cue.stepId || cue.runId !== s.step.runId || cue.stepId !== s.step.stepId ||
      typeof cue.text !== 'string' || cue.text.length > 2048) return false;
  if (cue.text !== s.cue) flushSync(() => publish({ ...s, cue: cue.text }));
  return true;
}
export function closePractice(root: HTMLElement, runId: string, restoreFocus = true) {
  if (current?.root !== root || current.step.runId !== runId) return;
  const { restoreCompactFocus } = current;
  flushSync(() => publish(null));
  // The theater takes the restored text synchronously and owns its own focus.
  if (restoreFocus) restoreCompactFocus?.();
}
export function dropPracticeTool(runId: string) {
  const s = current;
  if (!s?.tool || s.step.runId !== runId) return false;
  change(s, {tool:null, released:'escape'}, s.step.action === 'drop' ? {method:'escape'} : undefined);
  return true;
}
export function beginPracticeExport(runId: string) {
  const s = current;
  if (s?.step.runId === runId && s.step.action === 'export') {
    change(s, {history:true, controls:true, drawer:false});
  }
}

function controls(s: Session, surface: 'compact' | 'full') {
  const {step, tool} = s;
  const {action} = step;
  const options: GalgameOption[] = (step.choices || []).map(({text}, i) => ({
    label: String.fromCharCode(65+i), text,
  }));
  // Use the host's model-only portrait. Never copy custom user photos into practice.
  const avatar = (window as Window & {
    appChatAvatar?: {getModelAvatarDataUrl?(): string};
  }).appChatAvatar?.getModelAvatarDataUrl?.();
  const modelPortrait = avatar?.startsWith('data:image/') ? avatar : '/static/assets/ui/yui-lean.png';
  const messages: ChatMessage[] = s.lines.map(({role,text,time=''}, i) => ({
    id:'yui-guide-practice-' + i, role, time, status:'sent',
    author:role === 'user' ? i18n('theater.player', 'Player') : 'Yui',
    avatarUrl:role === 'user' ? '/static/icons/avatar/master-avatar.png' : modelPortrait,
    blocks:[{ type:'text', text, plain_text:true }],
  }));
  // Full chat has no capsule. Keep its live line outside the stored
  // transcript and the set of messages available to the export preview.
  if (surface === 'full' && s.cue && !s.controls) {
    messages.push({
      id: 'yui-guide-practice-cue', role: 'assistant', time: '', author: 'Yui', status: 'sent',
      avatarUrl: modelPortrait, blocks: [{ type: 'text', text: s.cue, plain_text: true }],
    });
  }
  const setDraft = (draft: string) => {
    if (action === 'send' && !s.complete && !step.fixedDraft) change(s, {draft});
  };
  const submit = (text: string, method: ComposerSubmitPayload['submitMethod']) => {
    if (step.fixedDraft) text = s.draft;
    if (action !== 'send' || s.complete || !text.trim()) return;
    const match = step.expected === undefined ? {} : {matched:text.trim() === step.expected.trim()};
    change(s, {draft:'', history:true, lines:[...s.lines, {role:'user',text:text.trim()}]}, {method,...match});
  };
  const toggle = () => change(s, {drawer:!s.drawer}, action === 'tools' && !s.drawer ? {method:'button'} : undefined);
  const activate = (id: string) => {
    if (id === 'export') return beginPracticeExport(step.runId);
    if (id === 'galgame' && action === 'inspiration') {
      change(s, {choices:true, drawer:false}, {method:'button'});
    } else if (tool && id === tool) {
      change(s, {tool:null, released:'button',drawer:false}, action === 'drop' ? {method:'button'} : undefined);
    } else if (!s.complete && (id === 'lollipop' && action === 'lollipop' || id === 'fist' && action === 'paw')) {
      change(s, {tool:id}, {method:'button'});
    }
  };
  const pick = (option: GalgameOption) => {
    const chosen = step.choices?.[options.indexOf(option)];
    if (chosen && action === 'choice' && !s.complete) {
      change(s, {choices:false, history:true,lines:[...s.lines,{role:'user',text:chosen.text}]}, {choiceId:chosen.id});
    }
  };
  const handles: CompactToolbarItemId[] = action === 'export' ? ['export'] :
    action === 'inspiration' ? ['galgame'] : ['lollipop','fist'];
  return { s, action, tool, messages, toggle, activate, handles, setDraft, submit, activateChoice:pick,
    canType:action === 'send' && !s.complete && !step.fixedDraft,
    props:{
      messages, composerDisabled:false, composerHidden:false, composerAttachments:[],
      galgameModeEnabled:s.choices, galgameOptions:s.choices ? options : [],
      onGalgameModeToggle:()=>activate('galgame'),onGalgameOptionSelect:pick,
    },
  };
}
export function usePractice(surface: 'compact' | 'full' = 'full') {
  const node = useContext(PracticeRoot);
  const s = useSyncExternalStore(subscribe, () => current?.root === node ? current : null, () => null);
  return useMemo(() => s && controls(s, surface), [s, surface]);
}
export type Practice = NonNullable<ReturnType<typeof usePractice>>;

export function practicePanel(p: Practice) {
  const {s,messages} = p;
  const ids = messages.map(m => m.id);
  const select = (list:string[]) => change(s,{selected:new Set(list)});
  return {
    practice:true, selectedIds:s.selected, selectedCount:s.selected.size, selectableCount:ids.length,
    // Follow new practice lines without scrolling on a cue or selection change.
    autoScrollToBottom:true, scrollToBottomRequestId:s.lines.length,
    previewOpen:s.preview, controlsOpen:s.controls,
    onAutoScrollToBottomChange:()=>{},
    onToggleMessage:(id:string)=>select(ids.filter(i=>s.selected.has(i)!==(i===id))),
    onSelectAll:()=>select(ids), onClearSelection:()=>select([]),
    onInvertSelection:()=>select(ids.filter(i=>!s.selected.has(i))),
    onRequestPreview:()=>{
      if (ids.length && s.selected.size === ids.length) change(s,{preview:true}, {method:'preview'});
    },
    onClosePreview:()=>change(s,{preview:false}),
    onBuildPreview:async()=>({previewKind:'empty' as const}),onCopyExport:async()=>{},onDownloadExport:async()=>{},
  };
}
export function practiceHistory(p: Practice, real: CompactHistory): CompactHistory {
  const {s, action} = p;
  const toggle = () => {
    if (!s.lines.length || s.controls) return;
    const requested = (action === 'history' && !s.history) || (action === 'fold' && s.history);
    change(s, { history: !s.history }, requested ? { method: 'button' } : undefined);
  };
  return {...real,compactExportHistoryOpen:s.history,compactExportHistoryMounted:s.history,
    compactExportHistoryClosingMessages:null,compactExportControlsVisible:s.controls,
    compactExportHistoryToggleLabel:s.history
      ? i18n('chat.compactHistoryHandleClose', 'Hide chat history')
      : i18n('chat.compactHistoryHandleOpen', 'Show chat history'),
    openCompactExportHistory:()=>{},closeCompactExportHistory:()=>{},
    handleCompactHistoryVisibilityPress:(e)=>{e.stopPropagation();},
    handleCompactHistoryVisibilityClick:toggle,handleCompactHistoryVisibilityPointerCancel:()=>{},
    handleCompactExportControlsToggle:()=>p.activate('export'),panelProps:practicePanel(p),
    restoreCompactExportHistoryToBottomForOutgoingMessage:()=>{},resetCompactExportControls:()=>{},
  };
}
