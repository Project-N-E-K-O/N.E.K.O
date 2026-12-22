import {createNextVideoQueue} from './next-video.mjs';
import {createAutomatic} from './automatic.mjs';
import {clock, when} from './format.mjs';

const LAUNCH_TOKEN_PREFIX = 'neko.watchTogether.launch.';
const LAUNCH_TOKEN_MAX_TTL_MS = 120000;

function consumeVerifiedLaunchIntent(search, requestedCharacter) {
  const launchToken = (search.get('launch_token') || '').trim();
  const hasLegacyParams = Boolean(
    (search.get('prepare_url') || '').trim()
    || (search.get('topic') || '').trim()
    || search.get('discover') === '1',
  );
  if (launchToken || hasLegacyParams) {
    try {
      const cleaned = new URL(location.href);
      cleaned.searchParams.delete('launch_token');
      cleaned.searchParams.delete('prepare_url');
      cleaned.searchParams.delete('topic');
      cleaned.searchParams.delete('discover');
      history.replaceState(null, '', cleaned);
    } catch (_) {}
  }
  if (!launchToken) return null;

  // Reject framed documents and cross-site referrers before consuming or acting on launch intents.
  let isTopLevel = true;
  try {
    if ('top' in window || 'self' in window) {
      isTopLevel = window.top === window.self;
    }
  } catch (_) {
    isTopLevel = false;
  }
  if (!isTopLevel) return null;

  try {
    const referrer = typeof document.referrer === 'string' ? document.referrer.trim() : '';
    if (referrer && new URL(referrer).origin !== new URL(location.href).origin) {
      return null;
    }
  } catch (_) {
    return null;
  }

  let storage = null;
  try {
    storage = window.localStorage || null;
  } catch (_) {
    storage = null;
  }
  if (!storage) return null;

  const storageKey = `${LAUNCH_TOKEN_PREFIX}${launchToken}`;
  let raw = null;
  try {
    raw = storage.getItem(storageKey);
    storage.removeItem(storageKey);
  } catch (_) {
    return null;
  }
  if (!raw) return null;

  let entry = null;
  try {
    entry = JSON.parse(raw);
  } catch (_) {
    return null;
  }
  if (!entry || typeof entry !== 'object') return null;

  const now = Date.now();
  const sessionId = (search.get('session_id') || '').trim();
  if (entry.token !== launchToken) return null;
  if (typeof entry.expires_at !== 'number' || entry.expires_at < now || (entry.expires_at - now) > LAUNCH_TOKEN_MAX_TTL_MS) {
    return null;
  }
  if (typeof entry.session_id !== 'string' || !entry.session_id || entry.session_id !== sessionId) {
    return null;
  }
  const boundCharacter = typeof entry.lanlan_name === 'string' ? entry.lanlan_name.trim() : '';
  if (boundCharacter && boundCharacter !== requestedCharacter) {
    return null;
  }

  if (entry.mode === 'prepare' && typeof entry.prepare_url === 'string' && entry.prepare_url.trim()) {
    return { mode: 'prepare', prepareUrl: entry.prepare_url.trim() };
  }
  if (entry.mode === 'discover') {
    const topic = typeof entry.topic === 'string' ? entry.topic.trim().slice(0, 200) : '';
    return { mode: 'discover', topic };
  }
  return null;
}

// `ui` holds optional presentation hooks from the trusted host page (confirmLong,
// decorateAnalysis, preparation, next, selected); the scene works without them.
export async function run(game, character, ui = {}) {
  const requestedCharacter = typeof character === 'string' ? character.trim() : '';
  const $ = id => document.getElementById(id);
  const t = (key, params) => window.i18n?.t?.(`watchTogether.${key}`, params) || key;
  const renderLanguage = () => document.documentElement?.lang || window.i18n?.language || new URLSearchParams(location.search).get('ui_lang') || '';
  const discoveryTopic = () => $('topic').value.trim() || Array.from(String(selected?.title || '').trim()).slice(0,200).join('');
  let media = null, watch = null, selected = null, writing = Promise.resolve();
  let avatar = null;
  let selectionGeneration = 0;
  let playbackGeneration = 0;
  let ending = null;
  let watchStarting = null;
  let playbackStart = null;
  let mountingController = null;
  let runtimeStarting = null;
  async function startRuntime(current) {
    // A late character reply also updates the host's heartbeat target. Resolve an
    // unbound launch before claiming the route, without waiting for the avatar.
    if(!requestedCharacter) {
      await characterReady;
      if(game.disposed || !current())return null;
    }
    if(game.runtime.state==='running')return {ok:true};
    if(['ended','inactive'].includes(game.runtime.state))game.runtime.reset({newSession:true});
    if(!runtimeStarting)runtimeStarting=game.runtime.start({lanlan_name:character}).finally(()=>{runtimeStarting=null;});
    return runtimeStarting;
  }
  let progressTimer = null, liveTimer = null, liveFlight = null, intermission = null, heldLines = [], heldEpoch = 0;
  // The media whose automatic-mode intermission has started; until then its end belongs to the intermission.
  let intermissionMedia = null;
  // preparingJob: the backend job a manual preparation is polling; it keeps running if the page stops waiting.
  let nextRow=null, queuedFor=null, preparing=false, preparingJob=null, userStartedAction=false;
  let automaticPending=false;
  const automatic=createAutomatic({
    report:error=>{status(error.message);if(error.name==='NotAllowedError')void stopAutomatic();},
    async advance(current) {
      if(!current())return true;
      // The finished video's intermission speaks before anything else plays.
      if(intermission){await intermission;if(!current())return true;}
      if(game.runtime.state!=='running') {
        const response=await startRuntime(current);
        if(!current() || game.disposed)return true;
        if(!response.ok || response.data?.ok===false)throw Error(response.data?.reason || 'Scene start failed');
      }
      if(media && !$('video').ended){
        if($('video').paused)await play();
        else prefetchNext();
        return true;
      }
      if(selected && !automaticPending) {
        automaticPending=true;
        await play();return true;
      }
      if(!nextRow) {
        if(!nextQueue.busy && !preparing) {
          queuedFor=null;prefetchNext();
        }
        return false;
      }
      const row=nextRow;nextRow=null;
      if(await load(row,true)) {
        if(!current())return true;
        automaticPending=true;
        await play();return true;
      }
      return false;
    },
  });
  async function stopAutomatic() {
    automatic.stop();automaticPending=false;$('automatic-enabled').checked=false;
    $('automatic-enabled').disabled=true;
    // Like a new selection: a running preparation stops reporting, so its card goes too.
    // Its stage text would go stale, so say where a started job ends up instead.
    if(preparing)status(t(preparingJob ? 'preparingInBackground' : 'choose'));
    const selection=++selectionGeneration;
    nextQueue.clear();queuedFor=null;ui.preparation?.(null);
    try {await releaseSelection(selection);}
    finally {$('automatic-enabled').disabled=false;updatePrepareButtons();}
  }
  const seenVideos=new Set();
  const updatePrepareButtons=()=>{
    $('prepare-button').disabled=automatic.enabled || preparing || nextQueue.busy;
    $('discover-button').disabled=automatic.enabled || preparing || nextQueue.busy;
  };
  const nextQueue=createNextVideoQueue(game,state=>{
    if(state.retry)queuedFor=null;
    if(state.candidate){seenVideos.add(state.candidate);if(seenVideos.size>512)seenVideos.delete(seenVideos.values().next().value);}
    if(state.history)void refreshHistory();
    if(state.status) {
      const key={idle:'nextIdle',searching:'nextSearching',preparing:'nextPreparing',ready:'nextReady',empty:'noCandidates',error:'nextFailed'}[state.status];
      $('next-status').textContent=[t(key),state.title,state.stage?t(state.stage):'',state.progress!=null?`${state.progress}%`:''].filter(Boolean).join(' · ');
      if(state.status==='idle')nextRow=null;
      if(state.row)nextRow=state.row;
      if(state.row && automatic.enabled && (!media || $('video').ended))automatic.next();
      $('next-video').disabled=!nextRow;
      ui.next?.(state);
    }
    updatePrepareButtons();
    if(state.released && media && !$('video').paused)prefetchNext();
  });
  function prefetchNext() {
    if((!automatic.enabled && (!$('prefetch-enabled').checked || !selected)) || nextQueue.busy || preparing || (selected && queuedFor===selected.id))return;
    queuedFor=selected?.id || null;
    void nextQueue.start({topic:discoveryTopic(),exclude:[...seenVideos].slice(-128),character,render_language:renderLanguage()});
  }
  const status = message => { $('status').textContent = message; };
  const confirmLong = info => ui.confirmLong ? ui.confirmLong(info)
    : window.confirm(`${info.title}\n${t('longWarning')}\n${Math.ceil(info.duration)}s`);
  // job -> title, for viewing rows the backend could not title.
  const titles = new Map();
  const warn = (message, error) => { try { game.logger?.warn?.(message, {error: String(error?.message || error)}); } catch (_) { /* Logging never blocks playback. */ } };
  // Real seconds until the next reaction (or the video end); 0 while one is playing.
  function reactionGap(time) {
    let gap = Infinity;
    for (const cue of selected?.events || []) {
      const at = Number(cue.at), length = Number.isFinite(cue.duration) && cue.duration > 0 ? cue.duration : 3;
      if (at <= time && time < at + length + 0.5) return 0;
      if (at > time) gap = Math.min(gap, at - time);
    }
    const remaining = Number($('video').duration) - time;
    const rate = Number($('video').playbackRate) > 0 ? Number($('video').playbackRate) : 1;
    // Timeline seconds pass faster at higher rates; lines are measured in real seconds.
    return (Number.isFinite(remaining) ? Math.min(gap, remaining) : gap) / rate;
  }
  // Generated lines that never started (the gap closed, playback paused or ended)
  // wait for the next gap or the intermission; the backend already consumed their cues.
  // Entries keep the time the line was generated, so retries never extend its 60-second life.
  const freshEntries = lines => lines.map(line => ({line, at: Date.now()}));
  // `epoch` is the value captured when the request started; a teardown in between discards the lines.
  function holdLines(entries, epoch) {
    if (epoch !== heldEpoch) return;
    const now = Date.now();
    heldLines = [...heldLines, ...entries].filter(entry => now - entry.at < 60000).slice(-3);
  }
  function takeHeldLines() {
    const now = Date.now(), entries = heldLines.filter(entry => now - entry.at < 60000);
    heldLines = [];
    return entries;
  }
  // Plugin responses held by the scene route. A line is written as soon as a response is held,
  // because the model and TTS take longer than most reaction gaps; it is spoken while playback
  // is paused, or once no reaction is due for LIVE_GAP_SECONDS and the line ends before the next.
  const LIVE_GAP_SECONDS = 5;
  // In automatic mode a finished video first speaks its intermission; once that has started, the
  // wait for the next video (still being found or prepared) is an ordinary moment for held lines.
  const awaitingIntermission = video => video.ended && automatic.enabled && intermissionMedia !== media;
  // A line that returns while the intermission runs is held for it, so the summary still comes first.
  const liveMoment = (video, duration) => !intermission && !video.seeking && !awaitingIntermission(video)
    && (video.paused || reactionGap(video.currentTime) >= Math.max(LIVE_GAP_SECONDS, duration + 0.5));
  function pollLive() {
    const current = media, row = selected, video = $('video'), generation = playbackGeneration, epoch = heldEpoch;
    if (liveFlight || intermission || !current || !row || video.seeking || awaitingIntermission(video)
        || game.runtime.state !== 'running') return;
    const flight = (async () => {
      let entries = takeHeldLines();
      if (!entries.length) entries = freshEntries((await game.media.request('live', {action:'interject', job:row.id, version:row.version, position:video.currentTime, gap:LIVE_GAP_SECONDS, render_language:renderLanguage()}))?.lines || []);
      for (let index = 0; index < entries.length; index++) {
        if (current !== media || generation !== playbackGeneration || !liveMoment(video, Number(entries[index].line.duration) || 0)) {
          holdLines(entries.slice(index), epoch);
          return;
        }
        let outcome;
        try { outcome = await current.say(entries[index].line); }
        catch (error) {
          // A line whose audio cannot be played is dropped; the lines after it were never tried.
          holdLines(entries.slice(index + 1), epoch);
          throw error;
        }
        // A line cut off after it started is not replayed; one that never started is kept.
        if (outcome === 'skipped') {
          holdLines(entries.slice(index), epoch);
          return;
        }
      }
    })().catch(error => warn('watch-together live line failed', error)).finally(() => { if (liveFlight === flight) liveFlight = null; });
    liveFlight = flight;
  }
  // Automatic mode: a one-line summary plus replies to held messages between videos.
  function startIntermission() {
    const current = media, row = selected, epoch = heldEpoch;
    if (!current || !row || intermission) return;
    intermissionMedia = current;
    const request = () => game.media.request('live', {action:'intermission', job:row.id, version:row.version, render_language:renderLanguage()});
    const task = (async () => {
      if (liveFlight) await Promise.race([liveFlight, new Promise(resolve => setTimeout(resolve, 20000))]);
      // Capture before asking: the interjection may settle (and clear liveFlight) while it answers busy.
      const pendingFlight = liveFlight;
      let result = await request();
      // The backend runs one generation per route; retry once after a slow interjection settles.
      if (result?.busy) { await pendingFlight; result = await request(); }
      const [summary, ...replies] = result?.lines || [];
      const queue = [...freshEntries(summary ? [summary] : []), ...takeHeldLines(), ...freshEntries(replies)];
      for (let index = 0; index < queue.length; index++) {
        if (current !== media || !automatic.enabled) break;
        let outcome;
        try { outcome = await current.say(queue[index].line); }
        catch (error) {
          // Same as a gap line: drop the unplayable one, keep the untried replies.
          holdLines(queue.slice(index + 1).filter(entry => entry.line !== summary), epoch);
          throw error;
        }
        if (outcome === 'skipped') {
          // Stop rather than wait out each remaining line; replies still wait for a gap in
          // the next video, while the summary belongs to this video only.
          holdLines(queue.slice(index).filter(entry => entry.line !== summary), epoch);
          break;
        }
      }
    })().catch(error => warn('watch-together intermission failed', error)).finally(() => { if (intermission === task) intermission = null; });
    intermission = task;
  }
  function renderUsage(stats) {
    if (!stats) { $('usage').textContent=t('unrecorded');return; }
    const value=key=>stats[key]==null || (Array.isArray(stats.calls) && !stats.calls.some(call=>call[key]!=null)) ? t('unrecorded') : String(stats[key]);
    const lines=[t('usageInput',{value:value('input_tokens')}),t('usageOutput',{value:value('output_tokens')}),t('usageTotal',{value:value('total_tokens')})];
    if(Array.isArray(stats.calls))lines.push(t('usageCalls',{value:stats.calls.length}));
    if(stats.missing_usage_calls)lines.push(t('usageMissingCalls',{value:stats.missing_usage_calls}));
    $('usage').textContent=`${lines.join('\n')}\n\n${t('usageNote')}`;
  }
  game.runtime.configure({payload:()=>({lanlan_name:character}),pageExit:true});
  let pendingProgress=null;
  const record = event => {
    if(event.type==='autoplay-blocked'){status(t('play'));void stopAutomatic();return;}
    if(event.type==='error') {
      if(automatic.enabled)void end(true).then(()=>automatic.next()).catch(error=>status(error.message));
      else {
        status(t('prepareFailed'));
        void releaseSelection(selectionGeneration);
      }
      return;
    }
    if (!watch || game.runtime.state !== 'running') return;
    const payload = {id:watch, position:event.position ?? $('video').currentTime,event};
    let queued={payload};
    if(event.type==='progress') {
      if(pendingProgress){pendingProgress.payload=payload;return;}
      pendingProgress=queued;
    } else pendingProgress=null;
    writing = writing.then(async () => {
      if(pendingProgress===queued)pendingProgress=null;
      await game.media.request('watch', queued.payload);
      void refreshWatches();
    })
      .catch(error => status(error.message));
    if(event.type==='ended' && automatic.enabled){startIntermission();automatic.next();}
  };
  async function releaseSelection(selection) {
    $('play').disabled=true;
    let failure;
    try {
      const result=await end();
      if(result?.ok===false || result?.data?.ok===false)failure=result.data?.reason || result.error?.message || t('unknown');
    } catch(error) {failure=error?.message || t('unknown');}
    if(selection!==selectionGeneration || game.disposed)return false;
    $('video').src=selected?.video || '';
    $('play').disabled=!selected;
    if(failure)status(failure);
    return !failure;
  }
  function end(keepRoute=false) {
    if(ending)return keepRoute?ending:ending.then(()=>end());
    ending=finishEnd(keepRoute).finally(()=>{ending=null;});
    return ending;
  }
  async function finishEnd(keepRoute=false) {
    playbackGeneration++;
    mountingController?.abort();mountingController=null;
    clearInterval(progressTimer); progressTimer = null;
    clearInterval(liveTimer); liveTimer = null;
    try {await runtimeStarting;}catch(_){}
    // Keep the route alive until an in-flight start has supplied its watch ID.
    try { await watchStarting; } catch (_) { /* A failed start has no watch to close. */ }
    record({type:'exit'}); media?.dispose(); media = null;
    $('video').controls = false; $('play').hidden = false;
    await writing; watch = null;
    // A torn-down session also forgets its in-flight live work, so the next one is not blocked by it.
    if (!keepRoute) { heldLines = []; heldEpoch++; liveFlight = null; intermission = null; }
    if (!keepRoute && !['idle','ended','inactive'].includes(game.runtime.state)) return game.runtime.end({reason:'user_exit'});
  }
  async function load(row,keepRoute=false) {
    if(!keepRoute){automatic.stop();automaticPending=false;$('automatic-enabled').checked=false;}
    const selection = ++selectionGeneration;
    ui.preparation?.(null);
    nextQueue.clear();queuedFor=null;
    $('play').disabled = true;
    const previous = selected;
    try {
    await end(keepRoute);
    if(selection!==selectionGeneration)return false;
    if (!keepRoute && game.runtime.state !== 'idle') game.runtime.reset({newSession:true});
    const loaded = await game.media.request('load', row);
    if(selection!==selectionGeneration)return false;
    if(loaded.status!=='ready')throw Error('Media is not ready');
    selected = loaded;
    if(selected.bvid)seenVideos.add(selected.bvid);
    if(selected.title)titles.set(selected.id,selected.title);
    const address = new URL(location.href);
    address.searchParams.set('job',selected.id);address.searchParams.set('version',selected.version);
    history.replaceState(null,'',address);
    $('title').textContent = selected.title;
    $('video').poster = selected.cover || '';
    $('video').src = selected.video || '';
    $('voice-label').textContent = `${t('savedAudio')} · ${selected.voice || t('unknown')}`;
    $('warnings').textContent = [...(selected.warnings || []),...(selected.warning_keys || []).map(t)].join('\n');
    renderUsage(selected.usage);
    $('events').replaceChildren();
    for (const cue of selected.events || []) {
      const button = document.createElement('button');
      button.textContent = `${clock(cue.at)} · ${cue.text}`;
      button.title = cue.reason || '';
      button.onclick = () => { $('video').currentTime = Math.max(0,cue.at-1); };
      $('events').append(button);
    }
    status(t('ready')); $('play').disabled = false;
    ui.selected?.(selected);
    return true;
    } catch(error) {
      if(selection!==selectionGeneration)return false;
      selected = previous;
      $('video').src = previous?.video || '';
      throw error;
    }
    finally { if(selection===selectionGeneration)$('play').disabled = !selected; }
  }
  function play() {
    if(playbackStart?.selection===selectionGeneration)return playbackStart.promise;
    const start={selection:selectionGeneration};
    start.promise=beginPlayback().finally(()=>{if(playbackStart===start)playbackStart=null;});
    playbackStart=start;
    return start.promise;
  }
  async function beginPlayback() {
    const selection = selectionGeneration;
    // A failed end leaves the previous SDK route established. Retry its
    // release only on an explicit Play, before starting a fresh route.
    if(!media && !automatic.enabled && game.runtime.state==='degraded') {
      if(!await releaseSelection(selection))return;
    }
    const playback = ++playbackGeneration;
    const stale = () => selection !== selectionGeneration || playback !== playbackGeneration || game.disposed;
    $('play').disabled = true;
    try {
      if (!media) {
        const response = await startRuntime(()=>!stale());
        if(stale())return;
        if (!response.ok || response.data?.ok === false) throw Error(response.data?.reason || 'Scene start failed');
        watchStarting = game.media.request('watch',{action:'start',job:selected.id,version:selected.version,automatic:automatic.enabled,report_superseded:true})
          .then(started=>{
            if(started.status==='superseded')return false;
            watch=started.id;
            return true;
          });
        let accepted;
        try { accepted=await watchStarting; } finally { watchStarting=null; }
        if(stale())return;
        if(!accepted) {
          // A newer source played while this pick was pending. Do not let
          // automatic playback retry it or choose another film in its place.
          status(t('ready'));
          await stopAutomatic();
          return;
        }
        await refreshWatches();
        if(stale())return;
        const controller=new AbortController();mountingController=controller;
        const mounted = await game.media.mount({video:$('video'),job:selected.id,version:selected.version,signal:controller.signal,onEvent:record,
          onCue:cue=>{ $('bubble').textContent = cue?.text || ''; avatar?.setEmotion(cue?'happy':'neutral'); }});
        if(stale()){mounted.dispose();return;}
        media = mounted;
        progressTimer = setInterval(()=>{if(!$('video').paused)record({type:'progress'});},5000);
        liveTimer = setInterval(pollLive,2500);
      }
      await media.play();
      if(stale())return;
      $('video').controls = true; $('play').hidden = true;
      status(t('playing'));
      prefetchNext();
    } catch(error) {
      if(stale())return;
      try { await end(automatic.enabled); } catch (_) { /* Preserve the original playback failure. */ }
      if(selection!==selectionGeneration || game.disposed)return;
      $('video').src = selected?.video || '';
      status(error.message);
      if(automatic.enabled && error.name==='AudioOwnershipError') {
        await stopAutomatic();status(error.message);return;
      }
      if(automatic.enabled)throw error;
    }
    finally { if(selection===selectionGeneration)$('play').disabled = !selected; }
  };
  $('play').onclick=()=>play().catch(error=>status(error.message));
  // The active scene owns speech. Ordinary/chat/plugin speech must not pause reactions.
  game.events.on('runtime-inactive',()=>{automatic.stop();$('automatic-enabled').checked=false;playbackGeneration++;media?.dispose();media=null;$('video').src=selected?.video || '';$('video').controls=false;$('play').hidden=false;clearInterval(progressTimer);clearInterval(liveTimer);liveTimer=null;heldLines=[];heldEpoch++;liveFlight=null;intermission=null;nextQueue.clear();queuedFor=null;});
  $('automatic-enabled').onchange=()=>{
    userStartedAction=true;
    if($('automatic-enabled').checked){automaticPending=!!media;automatic.start();}
    else void stopAutomatic().catch(error=>status(error.message));
    updatePrepareButtons();
  };
  $('watch-stop').onclick=()=>stopAutomatic().catch(error=>status(error.message));
  $('rate').onchange = () => { $('video').playbackRate = Number($('rate').value); };
  async function prepareVideo(url, source = 'manual') {
    if(nextQueue.busy)return;
    const selection = selectionGeneration;
    preparing=true;updatePrepareButtons();
    try {
      status(t('checking'));
      ui.preparation?.({stage_key:'checking'});
      let result = await game.media.request('prepare',{url,source,lanlan_name:character,render_language:renderLanguage()});
      while (result.confirmation_required) {
        if(selection!==selectionGeneration)return;
        const info = result.video;
        const accepted = await confirmLong(info);
        // An in-page dialog does not block like window.confirm: re-check the selection after it.
        if(selection!==selectionGeneration || game.disposed)return;
        if (!accepted) {
          status(t('cancelled')); return;
        }
        result = await game.media.request('prepare',{url:info.url,source,lanlan_name:character,confirmed_duration:info.duration,render_language:renderLanguage()});
      }
      preparingJob=result.id;
      if(selection===selectionGeneration)await end();
      while (!game.disposed) {
        const state = await game.media.request('preparation',{job:result.id});
        if(selection===selectionGeneration) {
          status(state.stage_key ? t(state.stage_key) : state.stage);
          if (state.usage) renderUsage(state.usage);
          ui.preparation?.(state);
        }
        if (state.status === 'awaiting_confirmation' && state.confirmation_required) {
          const info = state.confirmation_video;
          if(selection!==selectionGeneration) {
            await game.media.request('prepare',{confirmation_job:result.id,lanlan_name:character,accepted:false,confirmed_duration:info.duration});
            return;
          }
          const accepted = await confirmLong(info);
          // A selection made while the dialog was open releases the paid job instead of resuming it.
          const current = selection===selectionGeneration && !game.disposed;
          await game.media.request('prepare',{confirmation_job:result.id,lanlan_name:character,accepted:accepted && current,confirmed_duration:info.duration});
          if(!current)return;
          if (!accepted) {status(t('cancelled'));return;}
          continue;
        }
        if (['error','cancelled'].includes(state.status)) throw Error(state.stage_key ? t(state.stage_key) : (state.error || state.stage));
        if (state.status === 'ready' && state.persistence_complete!==false) {
          const history = await game.media.request('history');
          await refreshHistory();
          const row = history.analyses.find(item=>item.job===result.id && item.status==='ready');
          if (row) { if(selection===selectionGeneration)await load(row); break; }
          throw Error(t('prepareFailed'));
        }
        await new Promise(resolve=>setTimeout(resolve,1000));
      }
    } catch(error) {if(selection===selectionGeneration)status(error.message);}
    // One preparation runs at a time (`preparing`), so the card always belongs to this one.
    finally {
      preparing=false;preparingJob=null;updatePrepareButtons();ui.preparation?.(null);
      // The job left running after a stop has ended and the library is refreshed: the notice is done.
      if($('status').textContent===t('preparingInBackground'))status(t('choose'));
    }
  }
  $('prepare').onsubmit = event => {
    userStartedAction=true;
    event.preventDefault(); return prepareVideo($('url').value);
  };
  async function runManualDiscovery(explicitTopic = null) {
    if(nextQueue.busy || preparing)return;
    const generation=selectionGeneration;
    preparing=true;updatePrepareButtons();
    try {
      status(t('searching'));
      ui.preparation?.({stage_key:'searching'});
      const topic = typeof explicitTopic === 'string' ? explicitTopic : discoveryTopic();
      const result = await game.media.request('discover',{topic,exclude:[...seenVideos].slice(-128)});
      if(generation!==selectionGeneration || game.disposed)return;
      if (!result.video) {status(t('noCandidates'));return;}
      const info = result.video;
      $('discovery-result').textContent=[info.title,clock(info.duration),`${Math.round(Number(info.danmaku_per_minute) || 0)} ${t('density')}`].filter(Boolean).join(' · ');
      ui.preparation?.({stage_key:'checking',title:info.title,duration:info.duration});
      await prepareVideo(info.url,'discovery');
    } catch(error) {if(generation===selectionGeneration && !game.disposed)status(error.message);}
    finally {preparing=false;updatePrepareButtons();ui.preparation?.(null);}
  }
  $('discover').onsubmit = event => {
    userStartedAction=true;
    event.preventDefault(); return runManualDiscovery();
  };
  $('prefetch-enabled').onchange=()=>{
    if(!$('prefetch-enabled').checked){nextQueue.clear();queuedFor=null;}
    else if(media && !$('video').paused)prefetchNext();
  };
  $('next-video').onclick=async()=>{
    if(!nextRow)return;
    const row=nextRow;
    // Playback needs a fresh trusted Play gesture after asynchronous selection.
    try {if(await load(row,automatic.enabled) && automatic.enabled)await play();}catch(error){status(error.message);if(automatic.enabled)automatic.next();}
  };
  // The shared window controls bind before the SDK boots, so even a failed
  // initialization leaves Exit usable. This hook only handles scene cleanup.
  window.nekoBeforeWindowClose = async () => {
    $('exit').disabled = true;
    automatic.stop();
    nextQueue.dispose();
    selectionGeneration++;
    // Preserve the SDK's page-exit beacon if saving progress or ending the
    // route stalls/fails; disposing early would prevent that final release.
    const cleanup = end().then(()=>{
      if (['idle','ended','inactive'].includes(game.runtime.state)) game.dispose();
    },error=>status(error.message));
    let timer;
    try {
      await Promise.race([cleanup,new Promise(resolve=>{timer=setTimeout(resolve,1500);})]);
    } finally { clearTimeout(timer); }
  };
  let watchOffset=0, watchNext=null, watchGeneration=0, watchLoading=false, watchRefreshPending=false;
  $('watches-previous').onclick=()=>refreshWatches(Math.max(0,watchOffset-50));
  $('watches-next').onclick=()=>{if(watchNext!==null)return refreshWatches(watchNext);};
  async function refreshWatches(offset) {
    // Promise.then(record) passes its result; only explicit numeric offsets paginate.
    if(!Number.isInteger(offset)) {
      if(watchLoading){watchRefreshPending=true;return;}
      offset=watchOffset;
    }
    const generation=++watchGeneration;
    watchLoading=true;
    $('watches-previous').disabled=true;$('watches-next').disabled=true;
    try {
      const page=await game.media.request('watches',{offset});
      if(generation!==watchGeneration)return;
      watchOffset=offset;watchNext=page.next_offset ?? null;
      renderWatches(page.watches);
    }
    catch(error) { if(generation===watchGeneration)status(error.message); }
    finally {
      if(generation===watchGeneration) {
        watchLoading=false;
        $('watches-previous').disabled=watchOffset===0;
        $('watches-next').disabled=watchNext===null;
        if(watchRefreshPending) {
          watchRefreshPending=false;
          void refreshWatches();
        }
      }
    }
  }
  function renderWatches(rows) {
    $('watches').textContent = rows.length ? rows.map(row=>[
      row.title || titles.get(row.job) || row.job,
      row.completed ? t('watchCompleted') : row.progress==null ? t('unknown') : `${t('watchedTo')} ${clock(row.progress)}`,
      when(row.last_watched, renderLanguage()) || t('unknown'),
    ].join(' · ')).join('\n') : t('noWatches');
  }
  let historyOffset=0, historyNext=null, historyGeneration=0, historyLoading=false, historyRefreshPending=false;
  $('history-previous').onclick=()=>refreshHistory(Math.max(0,historyOffset-50));
  $('history-next').onclick=()=>{if(historyNext!==null)return refreshHistory(historyNext);};
  async function refreshHistory(offset) {
    if(!Number.isInteger(offset)) {
      if(historyLoading){historyRefreshPending=true;return;}
      offset=historyOffset;
    }
    const generation=++historyGeneration;
    historyLoading=true;
    $('history').ariaBusy='true';
    $('history-previous').disabled=true;$('history-next').disabled=true;
    try {
      const page=await game.media.request('history',{offset});
      if(generation!==historyGeneration)return;
      historyOffset=offset;historyNext=page.next_offset ?? null;
      renderHistory(page.analyses);
    } catch(error) {if(generation===historyGeneration)status(error.message);}
    finally {
      if(generation===historyGeneration) {
        historyLoading=false;
        $('history').ariaBusy='false';
        $('history-previous').disabled=historyOffset===0;$('history-next').disabled=historyNext===null;
        if(historyRefreshPending){historyRefreshPending=false;void refreshHistory();}
      }
    }
  }
  function renderHistory(rows) {
    $('history').replaceChildren();
    for (const row of rows) {
      const button = document.createElement('button');
      button.textContent = row.title || row.job;
      button.title = row.title || '';
      button.disabled = row.status !== 'ready';
      button.onclick = () => load(row).catch(error=>status(error.message));
      if(row.title)titles.set(row.job,row.title);
      ui.decorateAnalysis?.(button, row);
      $('history').append(button);
    }
  }
  // A failed load is not an empty library: a retry takes the rows' place.
  function showHistoryFailure() {
    const retry = document.createElement('button');
    retry.className = 'library-retry';
    retry.textContent = t('libraryFailed');
    retry.onclick = () => refreshHistory(historyOffset);
    $('history').replaceChildren();$('history').append(retry);$('history').ariaBusy = 'false';
  }
  status(t('choose'));
  // The first library page can take a while on a cold cache. It renders on its own while the
  // avatar mounts, and the finder stays usable meanwhile.
  const historyBoot = historyGeneration;
  $('history').ariaBusy = 'true';
  const firstPage = game.media.request('history').then(data => {
    // A refresh started meanwhile (a finished preparation) already rendered newer rows.
    if(historyGeneration===historyBoot) {
      renderHistory(data.analyses);$('history').ariaBusy='false';
      historyNext=data.next_offset ?? null;$('history-next').disabled=historyNext===null;
    }
    return data;
  }, error => {
    if(historyGeneration===historyBoot)showHistoryFailure();
    throw error;
  });
  firstPage.catch(() => { /* Awaited below. */ });
  // Consume and clear one-shot launch tokens/params immediately on boot — before awaiting
  // character lookup, VRM/Live2D avatar mount, or initial history — so slow avatar loading
  // cannot expire the 60s token and reloads never re-trigger.
  const bootSearch = new URLSearchParams(location.search);
  const pendingLaunchIntent = consumeVerifiedLaunchIntent(bootSearch, requestedCharacter);
  const bootJob = bootSearch.get('job');
  const bootVersion = bootSearch.get('version');
  const characterReady = game.media.request('character',{name:character}).then(info=>{
    character = info.lanlan_name || character;
    return info;
  }).catch(error=>{status(error.message);return null;});
  const info = await characterReady;
  if(game.disposed)return;
  if(info) {
    const type = info.model_type === 'live2d' ? 'live2d' : 'vrm';
    const path = type==='live2d'?info.live2d_path:info.vrm_path;
    if(path) {
      try { avatar = await game.avatar.mount({slot:'companion',model:{type,path},viewport:{mode:'container'},resize:{mode:'container'}}); }
      catch(error) { $('avatar').textContent = error.message; }
    }
  }
  let loadedFromQuery = false;
  try {
    const data = await firstPage;
    await refreshWatches();
    // The user may already have chosen, prepared or started automatic watching while the library loaded.
    if(selectionGeneration!==0 || preparing || automatic.enabled || userStartedAction)return;
    const match = data.analyses.find(row=>row.job===bootJob && (!bootVersion || row.version===bootVersion) && row.status==='ready');
    if(match) { loadedFromQuery = true; await load(match); return; }
    if(bootJob && bootVersion) { loadedFromQuery = true; await load({job:bootJob,version:bootVersion}); return; }
  } catch(error) { status(error.message); }
  if (!loadedFromQuery && !bootJob && pendingLaunchIntent && selectionGeneration === 0 && !preparing && !automatic.enabled && !userStartedAction && !game.disposed) {
    try {
      if (pendingLaunchIntent.mode === 'prepare') {
        $('url').value = pendingLaunchIntent.prepareUrl;
        ui.syncInput?.(pendingLaunchIntent.prepareUrl);
        await prepareVideo(pendingLaunchIntent.prepareUrl, 'manual');
      } else if (pendingLaunchIntent.mode === 'discover') {
        if (pendingLaunchIntent.topic) {
          $('topic').value = pendingLaunchIntent.topic;
          ui.syncInput?.(pendingLaunchIntent.topic, {kind: 'topic'});
        }
        await runManualDiscovery(pendingLaunchIntent.topic || '');
      }
    } catch(error) { status(error.message); }
  }
}
