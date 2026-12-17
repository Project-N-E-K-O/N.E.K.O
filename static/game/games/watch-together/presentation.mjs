// Trusted presentation hooks for scene.mjs: Qingchuang & Xinghui stage state,
// warm-up companion transitions, unified URL/topic finder, cards, and Developer Console.
// The scene keeps all playback state; these hooks only render it and forward clicks to its controls.
import {clock} from './format.mjs';

const BVID_RE = /^BV[0-9A-Za-z]{10}$/;
const BILIBILI_HOSTS = new Set(['www.bilibili.com', 'bilibili.com', 'm.bilibili.com']);
const BILIBILI_VIDEO_PATH_RE = /\/video\/BV[0-9A-Za-z]{10}(?:\/|$)/;
const TOPIC_MAX_LENGTH = 200;

const sliceTopic = text => Array.from(String(text || '').trim()).slice(0, TOPIC_MAX_LENGTH).join('');

const STEP_HEADING_KEYS = [
  'prepHeadingFind',
  'prepHeadingStage',
  'prepHeadingWarmup',
  'prepHeadingReady',
];

const STEP_WARMUP_KEYS = [
  ['warmupFind1', 'warmupFind2', 'warmupFind3'],
  ['warmupStage1', 'warmupStage2', 'warmupStage3'],
  ['warmupWarmup1', 'warmupWarmup2', 'warmupWarmup3'],
  ['warmupReady1', 'warmupReady2'],
];

const POKE_KEYS = ['pokeLine1', 'pokeLine2', 'pokeLine3'];

export function parseWatchTogetherInput(raw) {
  const trimmed = String(raw || '').trim();
  if (!trimmed) return {kind: 'empty'};
  if (BVID_RE.test(trimmed)) return {kind: 'url', url: trimmed};
  if (!/\s/.test(trimmed)) {
    const candidate = /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
    try {
      const parsed = new URL(candidate);
      const host = parsed.hostname.toLowerCase();
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        if (host === 'b23.tv' && parsed.pathname.length > 1) {
          return {kind: 'url', url: candidate};
        }
        if (BILIBILI_HOSTS.has(host) && BILIBILI_VIDEO_PATH_RE.test(parsed.pathname)) {
          return {kind: 'url', url: candidate};
        }
      }
    } catch (_) {
      // Non-URL input falls through to topic search.
    }
  }
  return {kind: 'topic', topic: trimmed};
}

export function mapStageToStep(stageKey) {
  switch (stageKey) {
    case 'searching':
    case 'checking':
    case 'readingVideo':
      return 0;
    case 'downloading':
      return 1;
    case 'extractingFrames':
    case 'extractingHotspots':
    case 'analyzing':
      return 2;
    case 'synthesizing':
      return 3;
    case 'ready':
      return 4;
    default:
      return 0;
  }
}

// restore() leaves maximize/fullscreen, so actions that lead to the finder or library can show it.
export function createPresentation({companion = '', restore = async () => {}} = {}) {
  const $ = id => document.getElementById(id);
  const tr = (key, params) => {
    const full = `watchTogether.${key}`;
    const value = window.i18n?.t?.(full, params);
    return value && value !== full ? value : key;
  };
  const narrow = () => window.matchMedia?.('(max-width: 899px)').matches;
  const reveal = element => { if (narrow()) element?.scrollIntoView({block: 'start', behavior: 'smooth'}); };
  const setBar = (bar, value) => {
    if (!bar) return;
    if (Number.isFinite(value)) bar.value = Math.max(0, Math.min(100, value));
    else bar.removeAttribute('value');
  };
  const mirrorDisabled = (source, target) => {
    if (!source || !target) return;
    const sync = () => { target.disabled = source.disabled; };
    new MutationObserver(sync).observe(source, {attributes: true, attributeFilter: ['disabled']});
    sync();
  };

  let current = null;
  let titled = '';
  let preparingTitle = '';
  let preparingDuration = 0;
  let preparingCover = '';
  let activePrep = false;
  let activePrepStep = 0;
  let activePrepStageKey = '';
  let nextReadyTitle = '';
  let bubbleOwner = 'none';
  let lastWarmupText = '';
  let warmupTimer = null;
  let warmupLineIdx = 0;
  let warmupStepRendered = -1;
  let pokeIdx = 0;
  let rateSelectController = null;
  let forcedInputKind = null;

  const stage = $('stage');
  const video = $('video');
  const playBtn = $('play');
  const endCard = $('end-card');
  const bubble = $('bubble');
  const backdrop = $('prep-backdrop');
  const backdropImg = $('prep-backdrop-img');
  const stageDot = $('stage-status-dot');

  const isPlaybackActive = () => Boolean(playBtn?.hidden && !video?.ended);

  function setBackdrop(src, mode) {
    if (!backdrop || !backdropImg) return;
    if (!src || mode === 'hidden') {
      backdrop.className = 'wt-backdrop';
      return;
    }
    if (backdropImg.getAttribute('src') !== src) {
      backdropImg.onerror = () => { backdrop.className = 'wt-backdrop'; };
      backdropImg.src = src;
    }
    backdrop.className = mode === 'blurred'
      ? 'wt-backdrop is-visible is-blurred'
      : 'wt-backdrop is-visible';
  }

  function clearWarmupTimer() {
    if (warmupTimer) {
      clearInterval(warmupTimer);
      warmupTimer = null;
    }
    warmupStepRendered = -1;
  }

  function setWarmupBubble(text) {
    if (!bubble || isPlaybackActive()) return;
    bubbleOwner = 'warmup';
    lastWarmupText = text;
    if (bubble.textContent === text) return;
    bubble.textContent = text;
    bubble.style.animation = 'none';
    void bubble.offsetWidth;
    bubble.style.animation = '';
  }

  function startWarmupRotation(step) {
    const clamped = Math.max(0, Math.min(step, STEP_WARMUP_KEYS.length - 1));
    const keys = STEP_WARMUP_KEYS[clamped] || STEP_WARMUP_KEYS[0];
    if (warmupTimer && warmupStepRendered === clamped) return;
    clearWarmupTimer();
    warmupStepRendered = clamped;
    warmupLineIdx = 0;
    setWarmupBubble(tr(keys[0]));
    warmupTimer = setInterval(() => {
      if (!activePrep || isPlaybackActive()) {
        clearWarmupTimer();
        return;
      }
      warmupLineIdx = (warmupLineIdx + 1) % keys.length;
      setWarmupBubble(tr(keys[warmupLineIdx]));
    }, 5500);
  }

  function syncStageChrome() {
    if (!stage) return;
    const playing = isPlaybackActive();
    const ended = Boolean(!endCard?.hidden || (video?.ended && current));
    let state = 'empty';
    if (activePrep && !current) {
      state = activePrepStageKey === 'searching' ? 'discovering' : 'preparing';
    } else if (playing) {
      state = 'playing';
    } else if (ended) {
      state = 'ended';
    } else if (current) {
      state = 'ready';
    }
    stage.dataset.state = state;

    const statusText = ($('status')?.textContent || '').trim();
    const warningsText = ($('warnings')?.textContent || '').trim();
    const titleText = ($('title')?.textContent || '').trim();
    const isDefaultChoose = statusText === tr('choose');
    const showHead = Boolean(
      titleText
      || warningsText
      || (!activePrep && statusText && !isDefaultChoose),
    );
    stage.dataset.head = showHead ? 'visible' : 'hidden';

    if (stageDot) {
      if (state === 'ready' || state === 'playing' || state === 'ended') {
        stageDot.className = 'nk-status-dot nk-status-dot--ok';
      } else if (state === 'discovering' || state === 'preparing') {
        stageDot.className = 'nk-status-dot nk-status-dot--primary';
      } else {
        stageDot.className = 'nk-status-dot nk-status-dot--warn';
      }
    }

    if (state === 'discovering' || state === 'empty' || state === 'playing') {
      setBackdrop('', 'hidden');
    } else if (state === 'preparing') {
      setBackdrop(preparingCover, preparingCover ? 'blurred' : 'hidden');
    } else if (state === 'ready') {
      setBackdrop(current?.cover || '', current?.cover ? 'clear' : 'hidden');
    } else if (state === 'ended') {
      setBackdrop(current?.cover || '', current?.cover ? 'blurred' : 'hidden');
    }

    if (playing) {
      clearWarmupTimer();
      // Only clear if the bubble still holds our own warm-up text; never clobber an opening cue (at: 0).
      if (bubbleOwner === 'warmup' && bubble && bubble.textContent === lastWarmupText) {
        bubble.textContent = '';
      }
      lastWarmupText = '';
      bubbleOwner = 'playback';
    } else if (activePrep) {
      startWarmupRotation(activePrepStep);
    } else {
      clearWarmupTimer();
      if (state === 'empty') {
        setWarmupBubble(tr('emptyBubble'));
      } else if (state === 'ready' && bubbleOwner !== 'playback') {
        setWarmupBubble(tr('readyBubble'));
      } else if (state === 'ended') {
        setWarmupBubble(tr('endBubble'));
      }
    }
  }

  function updateCompanionLabel() {
    const el = $('companion-name');
    if (!el) return;
    el.textContent = companion ? tr('companionBadge', {name: companion}) : '';
  }

  function updateDevScriptsTab() {
    const tab = $('dev-tab-cues');
    if (!tab) return;
    const count = current?.cueCount || 0;
    tab.textContent = count ? tr('devTabScriptsCount', {count}) : tr('devTabScripts');
  }

  function updatePlayReadyMeta() {
    const el = $('cue-count');
    if (!el || !current) return;
    const dur = clock(current.duration);
    el.textContent = dur ? tr('playReadyMeta', {duration: dur}) : tr('playReadyShort');
  }

  function updateEndNextHint() {
    const el = $('end-next-hint');
    if (!el) return;
    if (nextReadyTitle) {
      el.textContent = tr('endNextReady', {title: nextReadyTitle});
      el.hidden = false;
    } else {
      el.textContent = '';
      el.hidden = true;
    }
  }

  function updateLibraryCount() {
    const countEl = $('library-count');
    const historyEl = $('history');
    if (!countEl || !historyEl) return;
    const cards = historyEl.querySelectorAll('.video-card').length;
    countEl.textContent = cards ? tr('libraryCount', {count: cards}) : '';
  }

  const pageTitle = () => { document.title = titled ? `${titled} · ${tr('title')}` : tr('title'); };
  updateCompanionLabel();
  pageTitle();

  // Unified finder input: detects Bilibili link / BV ID vs topic, syncs hidden #topic for scene.mjs.
  const urlInput = $('url');
  const topicInput = $('topic');
  const discoverBtn = $('discover-button');
  const prepareBtn = $('prepare-button');
  const prepareForm = $('prepare');
  const detectHint = $('wt-finder-detect');

  function resolveFinderInput() {
    const raw = urlInput?.value || '';
    const trimmed = raw.trim();
    if (!trimmed) return {kind: 'empty'};
    if (forcedInputKind === 'topic') return {kind: 'topic', topic: trimmed};
    return parseWatchTogetherInput(raw);
  }

  function syncFinder() {
    if (!urlInput) return;
    const parsed = resolveFinderInput();
    const effectiveTopic = parsed.kind === 'topic' ? sliceTopic(parsed.topic) : '';
    if (topicInput) {
      topicInput.value = effectiveTopic;
    }
    if (detectHint) {
      if (parsed.kind === 'empty') {
        detectHint.hidden = true;
        detectHint.textContent = '';
      } else if (parsed.kind === 'url') {
        detectHint.hidden = false;
        detectHint.textContent = tr('finderDetectedUrl');
      } else {
        detectHint.hidden = false;
        detectHint.textContent = tr('finderDetectedTopic', {topic: effectiveTopic});
      }
    }
    if (prepareBtn) {
      const busy = Boolean(discoverBtn?.disabled);
      const isUrl = parsed.kind === 'url';
      const isActionableUrl = !busy && isUrl;
      prepareBtn.disabled = !isActionableUrl;
      prepareBtn.classList.toggle('nk-btn--primary', isActionableUrl);
      prepareBtn.classList.toggle('nk-btn--secondary', !isActionableUrl);
    }
  }

  if (urlInput) {
    urlInput.addEventListener('input', () => {
      forcedInputKind = null;
      syncFinder();
    });
    urlInput.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      const parsed = resolveFinderInput();
      if (parsed.kind === 'url') {
        urlInput.value = parsed.url;
        syncFinder();
        if (!prepareBtn?.disabled) {
          if (typeof prepareForm?.requestSubmit === 'function') prepareForm.requestSubmit();
          else prepareBtn?.click();
        }
      } else if (!discoverBtn?.disabled) {
        discoverBtn?.click();
      }
    });
  }

  if (prepareForm) {
    prepareForm.addEventListener('submit', event => {
      const parsed = resolveFinderInput();
      if (parsed.kind !== 'url') {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      if (urlInput) urlInput.value = parsed.url;
    }, {capture: true});
  }

  if (discoverBtn) {
    new MutationObserver(syncFinder).observe(discoverBtn, {attributes: true, attributeFilter: ['disabled']});
  }
  syncFinder();

  // Initialize NekoUI icon + custom select synced with native #rate (keeps scene.mjs onchange intact).
  function initNekoControls() {
    const ui = window.NekoUI;
    if (!ui) return;
    const iconHost = $('wt-finder-icon');
    if (iconHost && !iconHost.childElementCount && typeof ui.icon === 'function') {
      iconHost.appendChild(ui.icon('link'));
    }
    const rateSelect = $('rate');
    const rateMount = $('rate-mount');
    const rateWrap = rateSelect?.closest('.wt-rate-wrap');
    if (rateSelect && rateMount && !rateMount.childElementCount && typeof ui.createSelect === 'function') {
      const options = Array.from(rateSelect.options).map(opt => ({value: opt.value, label: opt.textContent}));
      rateSelectController = ui.createSelect({
        value: rateSelect.value || '1',
        options,
        ariaLabel: tr('speed'),
        onChange: nextValue => {
          if (rateSelect.value !== nextValue) {
            rateSelect.value = nextValue;
            rateSelect.dispatchEvent(new Event('change', {bubbles: true}));
          }
        },
      });
      rateMount.appendChild(rateSelectController.element);
      rateWrap?.classList.add('is-enhanced');
      rateSelect.tabIndex = -1;
      rateSelect.setAttribute('aria-hidden', 'true');
      rateSelect.addEventListener('change', () => {
        if (rateSelectController?.setValue) rateSelectController.setValue(rateSelect.value);
      });
    }
  }
  initNekoControls();

  // Empty stage actions.
  $('empty-discover').onclick = () => $('discover-button').click();
  mirrorDisabled($('discover-button'), $('empty-discover'));
  $('empty-paste').onclick = async () => { await restore(); reveal($('prepare')); $('url').focus({preventScroll: narrow()}); };
  $('empty-library').onclick = async () => { await restore(); reveal(document.querySelector('.library')); };

  // End card, manual mode only: automatic mode speaks its intermission and moves on by itself.
  video.addEventListener('ended', () => {
    endCard.hidden = $('automatic-enabled').checked || !$('title').textContent;
    syncStageChrome();
  });
  for (const type of ['play', 'seeking', 'emptied']) {
    video.addEventListener(type, () => {
      endCard.hidden = true;
      syncStageChrome();
    });
  }
  mirrorDisabled($('next-video'), $('end-next'));
  $('end-next').onclick = () => $('next-video').click();
  $('end-replay').onclick = () => { video.currentTime = 0; video.play().catch(() => {}); };
  $('end-pick').onclick = async () => {
    endCard.hidden = true;
    syncStageChrome();
    await restore();
    reveal(document.querySelector('.library'));
    (document.querySelector('.video-card:not(:disabled)') || $('url')).focus({preventScroll: narrow()});
  };

  // Gentle click-to-poke interaction on companion while not playing (coexists with drag in avatar-placement.mjs).
  const avatarPlacement = $('avatar-placement');
  if (avatarPlacement) {
    let downPos = null;
    avatarPlacement.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target === $('avatar-resize')) { downPos = null; return; }
      downPos = {x: event.clientX, y: event.clientY};
    });
    avatarPlacement.addEventListener('pointerup', event => {
      if (!downPos || isPlaybackActive()) { downPos = null; return; }
      const moved = Math.hypot(event.clientX - downPos.x, event.clientY - downPos.y);
      downPos = null;
      if (moved < 5) {
        pokeIdx = (pokeIdx + 1) % POKE_KEYS.length;
        setWarmupBubble(tr(POKE_KEYS[pokeIdx]));
      }
    });
    avatarPlacement.addEventListener('pointercancel', () => { downPos = null; });
  }

  // Observe status / warnings / title / play visibility / library list mutations from scene.mjs.
  for (const id of ['status', 'warnings', 'title']) {
    const node = $(id);
    if (node) new MutationObserver(syncStageChrome).observe(node, {childList: true, characterData: true, subtree: true});
  }
  if (playBtn) {
    new MutationObserver(syncStageChrome).observe(playBtn, {attributes: true, attributeFilter: ['hidden']});
  }
  const historyEl = $('history');
  if (historyEl) {
    new MutationObserver(updateLibraryCount).observe(historyEl, {childList: true});
  }

  // Deeply tucked Developer Console dialog (for debugging & troubleshooting only).
  const devDialog = $('dev-console-dialog');
  const openDevConsole = () => {
    if (!devDialog || devDialog.open) return;
    if (typeof devDialog.showModal === 'function') {
      devDialog.showModal();
      devDialog.focus({preventScroll: true});
    } else {
      devDialog.setAttribute('open', '');
    }
  };
  const closeDevConsole = () => {
    if (!devDialog?.open) return;
    if (typeof devDialog.close === 'function') devDialog.close();
    else devDialog.removeAttribute('open');
  };
  $('btn-open-dev-console')?.addEventListener('click', openDevConsole);
  $('btn-close-dev-console')?.addEventListener('click', closeDevConsole);
  devDialog?.addEventListener('click', event => {
    if (event.target === devDialog) closeDevConsole();
  });
  document.querySelectorAll('[data-dev-tab]').forEach(tab => {
    tab.addEventListener('click', () => {
      const target = tab.dataset.devTab;
      document.querySelectorAll('[data-dev-tab]').forEach(btn => {
        btn.setAttribute('aria-selected', String(btn.dataset.devTab === target));
      });
      document.querySelectorAll('[data-dev-panel]').forEach(panel => {
        panel.hidden = panel.dataset.devPanel !== target;
      });
    });
  });
  document.addEventListener('keydown', event => {
    if (!(event.ctrlKey || event.metaKey) || !event.shiftKey || event.key.toLowerCase() !== 'd') return;
    const active = document.activeElement;
    if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable)) return;
    event.preventDefault();
    if (devDialog?.open) closeDevConsole();
    else openDevConsole();
  });

  // Long-video confirmation. The scene runs one preparation at a time, so one dialog at most.
  const dialog = $('long-dialog');
  window.addEventListener('pagehide', () => {
    clearWarmupTimer();
    if (dialog?.open) dialog.close('cancel');
    closeDevConsole();
  });
  function confirmLong(info) {
    if (typeof dialog.showModal !== 'function') return window.confirm(`${info.title}\n${tr('longWarning')}\n${Math.ceil(info.duration)}s`);
    $('long-dialog-video').textContent = info.title || '';
    // Rounded up like the backend's limit: 300.04 seconds is over five minutes, shown as 5:01.
    $('long-dialog-duration').textContent = clock(Math.ceil(Number(info.duration)));
    dialog.returnValue = '';
    return new Promise(resolve => {
      // The backend expires an unanswered confirmation after five minutes.
      const timer = setTimeout(() => dialog.close('cancel'), 290000);
      dialog.addEventListener('close', () => { clearTimeout(timer); resolve(dialog.returnValue === 'confirm'); }, {once: true});
      dialog.showModal();
    });
  }

  window.addEventListener('localechange', () => {
    pageTitle();
    updateCompanionLabel();
    updateDevScriptsTab();
    updatePlayReadyMeta();
    updateEndNextHint();
    updateLibraryCount();
    syncFinder();
    if (activePrep) {
      const clampedStep = Math.max(0, Math.min(activePrepStep, STEP_HEADING_KEYS.length - 1));
      const headingEl = $('prep-heading');
      if (headingEl) headingEl.textContent = tr(STEP_HEADING_KEYS[clampedStep] || 'preparingTitle');
      if (activePrepStageKey) $('prep-stage').textContent = tr(activePrepStageKey);
      const keys = STEP_WARMUP_KEYS[clampedStep] || STEP_WARMUP_KEYS[0];
      if (!isPlaybackActive()) setWarmupBubble(tr(keys[warmupLineIdx % keys.length]));
    }
    syncStageChrome();
  });

  const isCurrent = (job, version) => !!current && job === current.job && version === current.version;

  function decorateAnalysis(button, row) {
    const make = (tag, properties) => Object.assign(document.createElement(tag), properties);
    const title = button.textContent, thumb = make('span', {className: 'thumb'});
    button.className = 'video-card';
    button.dataset.job = row.job;
    button.dataset.version = row.version || '';
    if (row.cover) {
      const image = make('img', {src: row.cover, alt: '', loading: 'lazy', decoding: 'async'});
      image.onerror = () => image.remove();
      thumb.append(image);
    }
    const length = clock(row.duration);
    if (length) thumb.append(make('span', {className: 'duration', textContent: length}));
    if (row.status !== 'ready') thumb.append(make('span', {className: 'badge', textContent: tr('unavailable')}));
    const meta = row.status === 'ready'
      ? (length ? tr('libraryReadyMeta', {duration: length}) : tr('libraryReadyShort'))
      : tr('unavailable');
    button.replaceChildren(
      thumb,
      make('span', {className: 'card-title', textContent: title}),
      make('span', {className: 'card-meta', textContent: meta}),
    );
    if (isCurrent(row.job, row.version)) button.setAttribute('aria-current', 'true');
  }

  function preparation(state) {
    if (!state) {
      activePrep = false;
      activePrepStep = 0;
      activePrepStageKey = '';
      preparingTitle = '';
      preparingDuration = 0;
      preparingCover = '';
      $('prep-card').hidden = true;
      if ($('prep-preview')) $('prep-preview').hidden = true;
      clearWarmupTimer();
      syncStageChrome();
      return;
    }

    activePrep = true;
    activePrepStageKey = state.stage_key || '';
    activePrepStep = mapStageToStep(activePrepStageKey);
    preparingTitle = state.title || state.confirmation_video?.title || preparingTitle;
    const rawDuration = Number(state.duration ?? state.confirmation_video?.duration);
    if (Number.isFinite(rawDuration) && rawDuration > 0) preparingDuration = rawDuration;
    if (state.cover) preparingCover = state.cover;

    const headingEl = $('prep-heading');
    const clampedStep = Math.max(0, Math.min(activePrepStep, STEP_HEADING_KEYS.length - 1));
    if (headingEl) headingEl.textContent = tr(STEP_HEADING_KEYS[clampedStep] || 'preparingTitle');

    const previewEl = $('prep-preview');
    const thumbWrap = $('prep-thumb-wrap');
    const thumbImg = $('prep-thumb');
    const metaEl = $('prep-meta');
    $('prep-title').textContent = preparingTitle;
    if (metaEl) {
      const durText = preparingDuration ? clock(preparingDuration) : '';
      metaEl.textContent = durText ? tr('prepDurationMeta', {duration: durText}) : '';
    }
    if (thumbWrap && thumbImg) {
      if (preparingCover) {
        if (thumbImg.getAttribute('src') !== preparingCover) {
          thumbImg.onerror = () => { thumbWrap.hidden = true; };
          thumbImg.src = preparingCover;
        }
        thumbWrap.hidden = false;
      } else {
        thumbWrap.hidden = true;
      }
    }
    if (previewEl) previewEl.hidden = !preparingTitle;

    document.querySelectorAll('#prep-steps .wt-step').forEach(node => {
      const idx = Number(node.dataset.step);
      node.classList.toggle('is-done', idx < activePrepStep);
      node.classList.toggle('is-active', idx === activePrepStep);
    });

    $('prep-stage').textContent = state.stage_key ? tr(state.stage_key) : (state.stage || '');
    const pctNum = state.progress == null ? NaN : Number(state.progress);
    setBar($('prep-progress'), pctNum);
    const pctEl = $('prep-pct');
    if (pctEl) {
      if (Number.isFinite(pctNum)) {
        pctEl.textContent = `${Math.max(0, Math.min(100, Math.round(pctNum)))}%`;
      } else {
        pctEl.textContent = activePrepStageKey === 'searching' ? tr('prepSearchingTag') : '';
      }
    }

    $('prep-card').hidden = false;
    syncStageChrome();
  }

  function next(state) {
    const bar = $('next-progress'), active = state.status === 'searching' || state.status === 'preparing';
    bar.hidden = !active;
    if (active) setBar(bar, state.status === 'preparing' && state.progress != null ? Number(state.progress) : NaN);
    const title = state.row?.title || state.title || '';
    $('next-video').title = title;
    nextReadyTitle = state.status === 'ready' ? title : '';
    updateEndNextHint();
  }

  function selected(row) {
    const count = Array.isArray(row.events) ? row.events.length : 0;
    current = {
      job: row.id,
      version: row.version,
      title: row.title || '',
      cover: row.cover || '',
      duration: row.duration,
      cueCount: count,
    };
    titled = row.title || '';
    bubbleOwner = 'none';
    pageTitle();
    updatePlayReadyMeta();
    updateDevScriptsTab();
    endCard.hidden = true;
    for (const card of document.querySelectorAll('.video-card')) {
      if (isCurrent(card.dataset.job, card.dataset.version)) card.setAttribute('aria-current', 'true');
      else card.removeAttribute('aria-current');
    }
    syncStageChrome();
    if (!$('automatic-enabled').checked) reveal($('stage'));
  }

  function syncInput(value, {kind = null} = {}) {
    if (!urlInput) return;
    forcedInputKind = kind === 'topic' ? 'topic' : null;
    urlInput.value = String(value || '');
    syncFinder();
  }

  syncStageChrome();
  return {confirmLong, decorateAnalysis, preparation, next, selected, syncInput};
}
