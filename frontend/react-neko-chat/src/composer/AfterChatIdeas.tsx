import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { i18n } from '../i18n';
import type { ChoiceOption, ChoicePrompt, ChoicePromptSource } from '../message-schema';
import { PracticeRoot as ChatMount } from '../practice';
import { NekoIcon } from '../ui/NekoIcon';

type Offer = {
  id: string;
  day: number;
  line: string;
  replies: [string, string];
  mode: 'open' | 'one' | 'fold';
  probeOnly?: boolean;
};
type Reason = 'edit' | 'picked' | 'dismissed' | 'busy' | 'hidden';
type Host = { show: (offer: Offer) => Promise<boolean>; close: (id: string) => void };
type Visit = {
  offer: Offer;
  timer: number;
  ready: (ok: boolean) => void;
  visible: boolean;
  pick?: number;
  fillFrame?: number;
};

// Only the mounted host can offer drafts. No chat messages, history entries,
// composer submissions or preferences are created by this bridge.
let host: Host | null = null;
export const afterChat: Host = {
  show(offer) {
    if (!host || !offer || typeof offer.id !== 'string' || !offer.id.trim() || offer.id.length > 192 ||
        !Number.isInteger(offer.day) || offer.day < 1 || offer.day > 15 ||
        !['open', 'one', 'fold'].includes(offer.mode) || typeof offer.line !== 'string' ||
        offer.line.length > 2048 || !Array.isArray(offer.replies) || offer.replies.length !== 2 ||
        !offer.replies.every(text => typeof text === 'string' && text.trim() && text.length <= 2048)) {
      return Promise.resolve(false);
    }
    const { id, day, line, replies, mode } = offer;
    if (offer.probeOnly !== undefined && typeof offer.probeOnly !== 'boolean') return Promise.resolve(false);
    return host.show({ id, day, line, replies: [replies[0], replies[1]], mode, probeOnly: offer.probeOnly });
  },
  close(id) { host?.close(id); },
};

function visible(el: HTMLElement | null) {
  if (!el?.isConnected || document.hidden || el.closest('[hidden], [inert], [aria-hidden="true"]')) return false;
  if (el.checkVisibility && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && r.left < window.innerWidth && r.right > 0 &&
    r.top < window.innerHeight && r.bottom > 0;
}

type StoryPrompt = ChoicePrompt & {
  sessionId: string;
  story: NonNullable<ChoicePrompt['story']>;
};

export function isStoryPrompt(prompt?: ChoicePrompt | null): prompt is StoryPrompt {
  return prompt?.source === 'new_user_icebreaker' && !!prompt.story &&
    !!prompt.sessionId?.startsWith('icebreaker-yui15-');
}

export function storyActionIds(prompt: StoryPrompt) {
  const { sessionId, story: { node, turn } } = prompt;
  return { sessionId, storyNode: node, ...(turn !== undefined ? { storyTurn: turn } : {}) };
}

function hitCenter(button: HTMLButtonElement | HTMLTextAreaElement | null) {
  if (!button || button.disabled || !visible(button)) return false;
  const r = button.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (button.contains(hit)) return true;
  // In compact mode the inline speech layer also activates the capsule on press.
  return button.matches('.compact-chat-capsule-button') && !!hit?.closest('.compact-chat-speech[data-speech-position="inline"]')
    && button.closest('.compact-chat-surface-shell')?.contains(hit) === true;
}

function readyComposer(root: HTMLElement, input: RefObject<HTMLTextAreaElement>) {
  const target = input.current ?? root.querySelector<HTMLButtonElement>('.compact-chat-capsule-button');
  return !input.current?.readOnly && hitCenter(target);
}

type StoryProps = {
  prompt?: ChoicePrompt | null;
  onChoiceSelect?: (option: ChoiceOption, source: ChoicePromptSource) => void;
  submitting: RefObject<boolean>;
};

// A receipt belongs to the actual question on screen. The host can render
// it again during an edit, or clear the prompt briefly between two turns.
function useStoryMount(
  prompt: StoryPrompt | null, root: HTMLElement | null, input: RefObject<HTMLTextAreaElement>,
  panel: RefObject<HTMLDivElement>, busy: boolean, hasDraft: boolean,
  composing: RefObject<HTMLTextAreaElement>,
) {
  const previous = useRef<{ key: string; ok?: boolean } | null>(null);
  const acceptedSession = useRef('');
  const [failed, setFailed] = useState('');
  const sessionId = prompt?.sessionId;
  const storyNode = prompt?.story.node;
  const turn = prompt?.story.turn;
  const key = sessionId && storyNode ? sessionId + ':' + storyNode + ':' + (turn ?? '') : '';
  const ongoing = previous.current?.key === key ||
    ((storyNode !== 'root' || (turn ?? 1) > 1) && sessionId === acceptedSession.current);
  const occupied = busy || (!ongoing && (hasDraft || (!!composing.current && composing.current === input.current)));

  useLayoutEffect(() => {
    if (!sessionId || !storyNode) {
      previous.current = null;
      setFailed('');
      return;
    }
    if (previous.current?.key === key && previous.current.ok !== undefined) return;
    const receipt = { key, ok: undefined as boolean | undefined };
    previous.current = receipt;
    let frame = 0;
    let timer = 0;
    const stop = () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
    const report = (ok: boolean) => {
      if (receipt !== previous.current || receipt.ok !== undefined) return;
      stop();
      receipt.ok = ok;
      if (ok) acceptedSession.current = sessionId;
      else setFailed(key);
      window.dispatchEvent(new CustomEvent('neko:yui15-story-mounted', {
        detail: { sessionId, storyNode, ...(turn !== undefined ? { turn } : {}), ok },
      }));
    };
    if (!root || occupied || !root.isConnected || document.hidden ||
        root.closest('[hidden], [inert], [aria-hidden="true"]')) {
      report(false);
      return;
    }
    const check = () => {
      const node = panel.current;
      const button = node?.querySelector<HTMLButtonElement>('.composer-choice-option');
      if (node?.dataset.yui15After === sessionId && node.dataset.storyNode === storyNode &&
          (turn === undefined || node.dataset.storyTurn === String(turn)) &&
          readyComposer(root, input) && hitCenter(button ?? null)) report(true);
      else frame = window.requestAnimationFrame(check);
    };
    timer = window.setTimeout(() => report(false), 1500);
    frame = window.requestAnimationFrame(check);
    return stop;
  }, [root, input, panel, sessionId, storyNode, turn, key, occupied]);

  return !occupied && failed !== key;
}

type Composer = StoryProps & {
  input: RefObject<HTMLTextAreaElement>;
  busy: boolean;
  hasDraft: boolean;
  setDraft: (text: string) => void;
  requestInput?: () => void;
};

export function useAfterChat({
  input, busy: occupied, hasDraft, setDraft, requestInput, prompt, onChoiceSelect, submitting,
}: Composer) {
  const busy = occupied || !!prompt;
  const story = isStoryPrompt(prompt) ? prompt : null;
  const root = useContext(ChatMount);
  const [visit, setVisit] = useState<Visit | null>(null);
  const active = useRef<Visit | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const composing = useRef<HTMLTextAreaElement | null>(null);
  const blocked = useRef(true);
  const storyPanel = useRef<HTMLDivElement>(null);
  // The final line belongs to the question just answered. It has no new
  // choice or receipt, and the host controls the reading/playback duration.
  const ending = story?.story.ending === true;
  const showStory = useStoryMount(ending ? null : story, root, input, storyPanel,
    occupied || !onChoiceSelect || story?.options.length !== 2, hasDraft, composing);

  const finish = useCallback((reason?: Reason) => {
    const current = active.current;
    if (!current) return;
    active.current = null;
    window.clearTimeout(current.timer);
    if (current.fillFrame !== undefined) window.cancelAnimationFrame(current.fillFrame);
    current.ready(false);
    setVisit(null);
    if (reason) window.dispatchEvent(new CustomEvent('neko:yui15-after-close', {
      detail: { id: current.offer.id, reason },
    }));
  }, []);

  useLayoutEffect(() => {
    blocked.current = busy || hasDraft;
    // Only the input events below establish an edit. A rollback or a
    // restored draft belongs to the earlier conversation, even if nonempty.
    if (hasDraft || busy) finish('busy');
  }, [busy, hasDraft, finish]);

  useLayoutEffect(() => {
    if (!root || root.id !== 'react-chat-window-root') return;
    const bridge: Host = {
      show(offer) {
        if (active.current || blocked.current || (composing.current && composing.current === input.current) || !root.isConnected || document.hidden ||
            root.closest('[hidden], [inert], [aria-hidden="true"]')) return Promise.resolve(false);
        if (offer.probeOnly) {
          return Promise.resolve(!submitting.current && readyComposer(root, input));
        }
        return new Promise<boolean>(ready => {
          const timer = window.setTimeout(() => finish('hidden'), 1500);
          const current = { offer, timer, ready, visible: false };
          active.current = current;
          setVisit(current);
        });
      },
      close(id) { if (active.current?.offer.id === id) finish(); },
    };
    host = bridge;
    const edit = (event: Event) => {
      if (!(event.target instanceof HTMLTextAreaElement) || event.target !== input.current) return;
      if (event.type === 'compositionend') { composing.current = null; return; }
      if (event.type === 'compositionstart') composing.current = event.target;
      finish('edit');
    };
    const hide = () => finish('hidden');
    const visibility = () => { if (document.hidden) hide(); };
    const edits = ['compositionstart', 'compositionend', 'beforeinput', 'input'];
    for (const name of edits) root.addEventListener(name, edit, true);
    window.addEventListener('react-chat-window:closed', hide);
    window.addEventListener('pagehide', hide);
    document.addEventListener('visibilitychange', visibility);
    return () => {
      if (host === bridge) host = null;
      for (const name of edits) root.removeEventListener(name, edit, true);
      window.removeEventListener('react-chat-window:closed', hide);
      window.removeEventListener('pagehide', hide);
      document.removeEventListener('visibilitychange', visibility);
      finish('busy');
    };
  }, [root, input, finish, submitting]);

  // The compact choice layer is a portal. Wait for its real placement and
  // hit target as well as a visible composer before acknowledging the offer.
  useLayoutEffect(() => {
    if (!visit || !root || active.current !== visit) return;
    let frame = 0;
    const check = () => {
      if (active.current !== visit) return;
      const composer = input.current ?? root.querySelector<HTMLButtonElement>('.compact-chat-capsule-button');
      const button = panel.current?.querySelector<HTMLButtonElement>(
        visit.offer.mode === 'fold' ? '[data-yui15-toggle]' : '[data-yui15-reply]',
      ) ?? null;
      if (visible(composer) && !composer?.disabled && visible(button) && button) {
        const rect = button.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        if (hit && button.contains(hit)) {
          visit.visible = true;
          window.clearTimeout(visit.timer);
          visit.ready(true);
          return;
        }
      }
      frame = window.requestAnimationFrame(check);
    };
    frame = window.requestAnimationFrame(check);
    const observer = new MutationObserver(() => {
      if (!root.isConnected) finish('busy');
      else if (root.closest('[hidden], [inert], [aria-hidden="true"]')) finish('hidden');
    });
    for (let node: HTMLElement | null = root; node; node = node.parentElement) {
      observer.observe(node, { childList: true, attributes: true, attributeFilter: ['hidden', 'inert', 'aria-hidden'] });
    }
    return () => { window.cancelAnimationFrame(frame); observer.disconnect(); };
  }, [root, visit, input, finish]);

  const fill = useCallback((item: Visit) => {
    if (active.current !== item || item.pick === undefined) return;
    const field = input.current;
    if (!field) return;
    if (blocked.current || composing.current === field || field.readOnly || field.disabled) return finish('busy');
    if (!visible(field)) return finish('hidden');
    setDraft(item.offer.replies[item.pick]);
    field.focus({ preventScroll: true });
    finish('picked');
  }, [input, setDraft, finish]);

  // A controlled capsule can mount a textarea in the same update as a
  // rollback. Let the host's draft restoration effects run before filling it.
  useEffect(() => {
    if (!visit || active.current !== visit || visit.pick === undefined ||
        !input.current || visit.fillFrame !== undefined) return;
    visit.fillFrame = window.requestAnimationFrame(() => {
      visit.fillFrame = undefined;
      fill(visit);
    });
  });

  // Story choices live in the original choice slots in App and FullChatSurface.
  // Only a draft-only offer has its own controls. Never render both surfaces.
  const activeStory = story && (ending ? !!root && !occupied && !!onChoiceSelect : showStory)
    ? story : null;
  const selectStory = useCallback((option: ChoiceOption) => {
    if (!activeStory || submitting.current ||
        (composing.current && composing.current === input.current)) return;
    onChoiceSelect?.({ ...option, ...storyActionIds(activeStory) }, 'new_user_icebreaker');
  }, [activeStory, input, onChoiceSelect, submitting]);

  useEffect(() => {
    if (!activeStory) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented || event.repeat ||
          event.keyCode === 229 || (composing.current && composing.current === input.current)) return;
      const target = event.target;
      if (target instanceof Element && target !== document.body && !root?.contains(target) &&
          !storyPanel.current?.contains(target)) return;
      event.preventDefault();
      event.stopPropagation();
      selectStory({ choice: 'dismiss', label: i18n('chat.previewClose', 'Close') });
    };
    window.addEventListener('keydown', dismiss, true);
    return () => window.removeEventListener('keydown', dismiss, true);
  }, [activeStory, input, root, selectStory]);

  const storySlot = activeStory && !ending ? {
    ref: storyPanel,
    'data-yui15-after': activeStory.sessionId,
    'data-story-node': activeStory.story.node,
    'data-story-turn': activeStory.story.turn,
  } : undefined;
  const pick = (index: number) => {
    if (!visit || active.current !== visit || !visit.visible || visit.pick !== undefined) return;
    visit.pick = index;
    if (input.current) return fill(visit);
    if (!requestInput) return finish('busy');
    visit.timer = window.setTimeout(() => finish('busy'), 1000);
    requestInput();
  };
  const afterIdeas = visit && !busy && !hasDraft
    ? <AfterChatIdeas key={visit.offer.id} offer={visit.offer} panel={panel}
        pick={pick} dismiss={() => finish('dismissed')} />
    : null;
  return { afterIdeas, activeStory, storySlot, selectStory };
}

function AfterChatIdeas({ offer, panel, pick, dismiss }: {
  offer: Omit<Offer, 'replies'> & { replies: string[] };
  panel: RefObject<HTMLDivElement>; pick: (index: number) => void; dismiss: () => void;
}) {
  const ending = offer.replies.length === 0;
  const [mode, setMode] = useState(offer.mode);
  const ideas = i18n('chat.toolDrawerChoices', 'Ideas');
  const close = i18n('chat.previewClose', 'Close');
  useLayoutEffect(() => {
    const frame = window.requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    });
    return () => window.cancelAnimationFrame(frame);
  }, [mode]);
  return (
    <div ref={panel} className="composer-galgame-slot is-open after-chat-ideas"
      data-yui15-after={offer.id} data-neko-capture-mask="choices" data-mode={mode} onMouseDown={event => event.preventDefault()}>
      <div className="icebreaker-reply-hint after-chat-heading">
        {offer.line && <span>{offer.line}</span>}
        {!ending && <button type="button" data-yui15-toggle="" aria-expanded={mode === 'open'}
          onClick={() => setMode(mode === 'open' ? 'fold' : 'open')}>
          <NekoIcon name="choices" />{ideas}<NekoIcon name={mode === 'open' ? 'chev-up' : 'chev-down'} />
        </button>}
        <button type="button" data-yui15-dismiss="" aria-label={close} onClick={dismiss}><NekoIcon name="x" /></button>
      </div>
      {!ending && mode !== 'fold' && <div className="composer-galgame-options" role="group" aria-label={ideas}>
        {offer.replies.slice(0, mode === 'one' ? 1 : 2).map((text, index) => (
          <button key={index} type="button" className="composer-galgame-option"
            data-yui15-reply={index}
            onClick={() => pick(index)}>
            <NekoIcon name="edit" /><span>{text}</span>
          </button>
        ))}
      </div>}
    </div>
  );
}
