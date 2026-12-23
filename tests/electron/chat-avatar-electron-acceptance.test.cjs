'use strict';

// Opt-in native integration: real Electron renderer/IPC, production PC preload
// entries + IPC router, and production backend avatar endpoints on isolated data.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const http = require('node:http');
const { spawn } = require('node:child_process');

const root = path.resolve(__dirname, '../..');

async function freePort() {
  const server = net.createServer();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return port;
}

// The avatar host starts the character router without the full memory server.
// Give all reconnecting windows the real prompt-locale HTTP contract, scoped
// to this test's synthetic identities and never to the user's memory port.
async function startPromptLocaleServer() {
  const server = http.createServer((request, response) => {
    if (request.method !== 'GET' || !/^\/prompt-locale\/[AB]$/.test(request.url)) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, {'Content-Type': 'application/json'});
    response.end(JSON.stringify({success: true, language: null, order: 0, effective_language: 'zh-CN'}));
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  return server;
}

async function waitUntil(check, timeout = 30000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try { if (await check()) return; } catch (_) {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('Native avatar acceptance readiness timed out');
}

function electronMain() {
  return String.raw`
const { app, BrowserWindow, ipcMain } = require('electron');
const path = require('node:path');
const assert = require('node:assert/strict');
const fs = require('node:fs');
app.setPath('userData', process.env.NEKO_AVATAR_PROFILE);
app.commandLine.appendSwitch('disable-gpu');
const pc = process.env.NEKO_PC_ROOT;
const base = process.env.NEKO_AVATAR_BASE;
const windows = {};
const evidence = [];
const A = 'a'.repeat(32), B = 'b'.repeat(32);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function evaluate(win, code) { return win.webContents.executeJavaScript(code); }
async function until(win, code, message) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    if (await evaluate(win, code)) return;
    await pause(50);
  }
  throw new Error(message + ': ' + await evaluate(win, 'JSON.stringify({identity:appChatAvatarState.getIdentity(),record:appChatAvatarState.getRecord(),error:appChatAvatarState.getError()?.message,edit:appChatAvatar.getCustomEditState?.()})'));
}
async function makeWindow(name, entry, partition) {
  const win = new BrowserWindow({show:false,width:900,height:900,webPreferences:{
    preload:entry ? path.join(pc,'src/preload/entries',entry+'.js') : undefined,partition,
    contextIsolation:false,nodeIntegration:false,sandbox:false,backgroundThrottling:false,
  }});
  windows[name] = win;
  win.webContents.on('preload-error', (_event, _file, error) => console.error('PRELOAD_ERROR',error.stack));
  // Match the production window manager: newly loaded chat renderers request
  // the pet bridge's current socket readiness through its real IPC handler.
  if (name === 'chat' || name === 'fullChat') win.webContents.on('dom-ready', () => {
    if (windows.pet && !windows.pet.isDestroyed()) windows.pet.webContents.send('neko:ws-trigger-ready-recheck');
  });
  await win.loadURL(base+'/acceptance');
  await until(win, '!!appChatAvatarState.getRecord()', name+' initial record');
  return win;
}
// Only the model raster is synthetic. The real preload and interpage domains
// transport both the manual source request and its reply across partitions.
async function installManualCropFixture(pathname) {
  history.replaceState(null, '', pathname);
  window.cubism4Model = 'same-model';
  function load(src, domain) {
    return new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = src;
      if (domain) script.dataset.initDomain = domain;
      script.onload = resolve;
      script.onerror = () => reject(new Error('Failed to load ' + src));
      document.head.appendChild(script);
    });
  }
  await load('/static/dist/app-shell/init.js', 'cross-window-bus');
  await load('/static/tutorial/core/guide-helpers.js');
  await load('/static/tutorial/yui-guide/common.js');
  await load('/static/dist/app-shell/init.js', 'interpage');
  const channel = window.appInterpage?.nekoBroadcastChannel;
  if (!channel || window.nekoCrossWindowBus?.getTransportMode() !== 'electron-ipc') {
    throw new Error('Native cross-window bus unavailable on ' + pathname);
  }
  function raster(size, noise) {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext('2d');
    if (noise) {
      // Reproducible high-entropy pixels keep the encoded source above 512 KiB.
      const pixels = ctx.createImageData(size, size);
      let seed = 34259;
      for (let i = 0; i < pixels.data.length; i += 4) {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        pixels.data[i] = seed >>> 24;
        pixels.data[i + 1] = (seed >>> 16) & 255;
        pixels.data[i + 2] = (seed >>> 8) & 255;
        pixels.data[i + 3] = 255;
      }
      ctx.putImageData(pixels, 0, 0);
    } else {
      ctx.fillStyle = '#438dbe';
      ctx.fillRect(0, 0, size, size);
    }
    return canvas.toDataURL('image/png');
  }

  const probe = window.__manualCrop = { sources: [], replies: [], thumbnails: 0 };
  if (pathname === '/') {
    const large = raster(512, true);
    const small = raster(512, false);
    const dataUrl = raster(320, false);
    probe.thumbnail = dataUrl;
    window.avatarPortrait = {
      async capture({ includeSourceDataUrl }) {
        const result = { dataUrl, modelType: 'live2d' };
        if (includeSourceDataUrl) {
          result.sourceDataUrl = probe.large ? large : small;
          result.cropRectPixels = { x: 0, y: 0, width: 512, height: 512 };
          probe.sources.push(result.sourceDataUrl.length);
        }
        return result;
      },
    };
    return { large: large.length, small: small.length };
  }

  if (!window.__NEKO_MULTI_WINDOW__ || typeof window.__nekoRequestAvatarPreview !== 'function') {
    throw new Error('Chat preload missing on ' + pathname);
  }
  channel.addEventListener('message', ({ data }) => {
    if (data?.action === 'avatar_capture_result') {
      probe.replies.push({ reason: data.reason || '', error: !!data.error, bytes: data.sourceDataUrl?.length || 0 });
    }
  });
  window.addEventListener('neko:avatar-preview-ipc-result', () => { probe.thumbnails++; });
  window.safeT = key => key;
  // Use different pixels from the Pet thumbnail. A length-only comparison would
  // miss a wrong replacement of the current portrait.
  probe.original = raster(48, false);
  appChatAvatar.setExternalAvatar(probe.original, 'live2d');
  document.getElementById('avatarPreviewButton').click();
  probe.refresh = document.getElementById('chatAvatarPreviewRefreshButton');
  probe.image = document.getElementById('chat-avatar-preview-image');
  probe.note = document.getElementById('chat-avatar-preview-note');
  probe.popup = document.getElementById('chat-avatar-preview-popup');
  probe.refreshSource = () => {
    if (probe.refresh.hidden || probe.refresh.disabled) throw new Error('Refresh unavailable');
    probe.replies.length = 0;
    probe.thumbnails = 0;
    probe.refresh.click();
  };
  probe.snapshot = () => ({
    replies: probe.replies, thumbnails: probe.thumbnails,
    cropping: probe.popup.classList.contains('is-cropping'),
    note: probe.note.hidden ? '' : probe.note.textContent,
    preserved: !probe.image.hidden && probe.image.src === probe.original &&
      appChatAvatar.getCachedPreview()?.dataUrl === probe.original &&
      appChatAvatar.getCurrentAvatarDataUrl() === probe.original,
    saved: !!appChatAvatarState.getRecord()?.data_url,
    errors: document.getElementById('acceptance-errors').textContent,
  });
}

async function verifyManualCrop(pet, chats, previewChannel) {
  const install = (win, route) => evaluate(win, '(' + installManualCropFixture.toString() + ')(' + JSON.stringify(route) + ')');
  const sizes = await install(pet, '/');
  assert.ok(sizes.large > 512 * 1024 && sizes.small < 512 * 1024);
  for (const [chat, route] of chats) {
    await install(chat, route);
    await until(chat, '!__manualCrop.popup.hidden && !__manualCrop.refresh.disabled && __manualCrop.snapshot().preserved',
      route + ' initial portrait');
    await evaluate(pet, '__manualCrop.sources.length = 0; __manualCrop.large = true');
    await evaluate(chat, '__manualCrop.refreshSource()');
    await until(chat, '__manualCrop.replies.length > 0 && !__manualCrop.refresh.disabled', route + ' source rejection');
    const rejected = await evaluate(chat, '__manualCrop.snapshot()');
    assert.deepEqual(rejected, {
      replies: [{ reason: 'source-payload-too-large', error: true, bytes: 0 }],
      thumbnails: 0, cropping: false, note: 'chat.avatarPreviewCropSourceTooLarge',
      preserved: true, saved: false, errors: '',
    }, route + ' must explicitly reject the source without applying a thumbnail');

    // Deliver the earlier automatic thumbnail *after* the source rejection,
    // through the same result channel used by the production Chat preload.
    chat.webContents.send(previewChannel, {
      dataUrl: await evaluate(pet, '__manualCrop.thumbnail'), modelType: 'live2d',
    });
    await until(chat, '__manualCrop.thumbnails === 1', route + ' delayed startup preview');
    assert.deepEqual(await evaluate(chat, '__manualCrop.snapshot()'), { ...rejected, thumbnails: 1 },
      route + ' late startup result must not replace the manual error or previous portrait');

    await evaluate(pet, '__manualCrop.large = false');
    await evaluate(chat, '__manualCrop.refreshSource()');
    await until(chat, '__manualCrop.popup.classList.contains("is-cropping") && document.getElementById("avatar-cropper-img").naturalWidth === 512',
      route + ' normal source enters the cropper');
    const accepted = await evaluate(chat, '__manualCrop.snapshot()');
    assert.deepEqual(accepted.replies, [{ reason: '', error: false, bytes: sizes.small }]);
    assert.equal(accepted.thumbnails, 0);
    assert.equal(accepted.saved, false);
    assert.equal(accepted.errors, '');
    assert.deepEqual(await evaluate(pet, '__manualCrop.sources'), [sizes.large, sizes.small]);
    await evaluate(chat, 'appChatAvatar.hidePopup()');
    evidence.push(route + ' preserves the old preview on oversized source and accepts the next 512px crop over Electron IPC');
  }
}

async function verifyThumbnailOnlyChat(chat, route, previewChannel) {
  // Older shells expose the preview IPC but no cross-window source channel.
  // Keep the actual Pet, IPC router and preload active for this compatibility path.
  await until(chat, '__manualCrop.popup.hidden', route + ' crop popup closed');
  await evaluate(chat, '__manualCrop.channel = appInterpage.nekoBroadcastChannel; appInterpage.nekoBroadcastChannel = null');
  try {
    // The production router selects the visible full window, otherwise compact.
    if (chat === windows.fullChat) {
      chat.setSkipTaskbar(true);
      chat.setFocusable(false);
      chat.setOpacity(0);
      chat.showInactive();
    }
    await evaluate(chat, 'document.getElementById("avatarPreviewButton").click()');
    await until(chat, '!__manualCrop.popup.hidden && !__manualCrop.refresh.disabled', route + ' thumbnail popup');
    await evaluate(chat, '__manualCrop.refreshSource()');
    await until(chat, '__manualCrop.thumbnails === 1 && !__manualCrop.refresh.disabled && __manualCrop.image.naturalWidth === 320',
      route + ' real Pet thumbnail');
    const first = await evaluate(chat, '__manualCrop.snapshot()');
    assert.deepEqual(first, {
      replies: [], thumbnails: 1, cropping: false, note: 'chat.avatarPreviewCropSourceUnavailable',
      preserved: false, saved: false, errors: '',
    }, route + ' must explain the lack of a full source');
    chat.webContents.send(previewChannel, {
      dataUrl: await evaluate(chat, '__manualCrop.original'), modelType: 'live2d',
    });
    await until(chat, '__manualCrop.thumbnails === 2 && __manualCrop.image.naturalWidth === 48',
      route + ' delayed second thumbnail');
    assert.deepEqual(await evaluate(chat, '__manualCrop.snapshot()'), { ...first, thumbnails: 2, preserved: true },
      route + ' must still explain that a thumbnail cannot be cropped');
    evidence.push(route + ' legacy IPC accepts a second thumbnail without removing the manual crop warning');
  } finally {
    await evaluate(chat, 'appChatAvatar.hidePopup(); appInterpage.nekoBroadcastChannel = __manualCrop.channel; void 0');
    if (chat === windows.fullChat) chat.hide();
  }
}

async function choose(win, width, height) {
  await evaluate(win, '(async()=>{ appChatAvatar.showPopup(document.getElementById("avatarPreviewButton")); const canvas=document.createElement("canvas");canvas.width='+width+';canvas.height='+height+';const ctx=canvas.getContext("2d");ctx.fillStyle="#d43256";ctx.fillRect(canvas.width/4,canvas.height/4,canvas.width/2,canvas.height/2);const blob=await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));const file=new File([blob],"transparent.png",{type:"image/png"}); const input=document.getElementById("chat-avatar-file-input");const dt=new DataTransfer();dt.items.add(file);input.files=dt.files;input.dispatchEvent(new Event("change",{bubbles:true})); })()');
  await until(win, 'document.getElementById("chat-avatar-preview-popup").classList.contains("is-cropping")', 'crop opens');
}
async function cropAndSave(win) {
  await evaluate(win, 'document.getElementById("avatar-cropper-save").click()');
  await until(win, '!document.getElementById("chat-avatar-save").hidden', 'candidate ready');
  await evaluate(win, 'document.getElementById("chat-avatar-save").click()');
  await until(win, '!!appChatAvatarState.getRecord()?.data_url', 'upload saved');
  await until(win, '!appChatAvatarEditor.getState().busy && !appChatAvatarEditor.getState().editing && !document.getElementById("chat-avatar-preview-popup").classList.contains("is-cropping")', 'saved editor retires draft');
}
async function finishAcceptance() {
  for (const [name, win] of Object.entries(windows)) {
    assert.equal(await evaluate(win, 'document.getElementById("acceptance-errors").textContent'), '', 'uncaught script errors in ' + name);
  }
  console.log('NEKO_CHAT_AVATAR_ACCEPTANCE ' + JSON.stringify({electron:process.versions.electron,chromium:process.versions.chrome,checks:evidence}));
  app.exit(0);
}
app.whenReady().then(async()=>{
  try {
    ipcMain.handle('get-dark-mode',()=>false);
    ipcMain.handle('set-dark-mode',(_event,value)=>!!value);
    ipcMain.handle('neko:host:is-maximized',()=>false);
    ipcMain.on('neko:input-region-backend', event=>{event.returnValue={backend:'acceptance',canUseSetShape:false,hasSetShapeMethod:false,patch:{verified:false}};});
    require(path.join(pc,'src/ipc-router')).setupIPCRouter({getWindows:()=>windows,log:()=>{}});
    // These synchronous boot queries normally belong to PC main.js and the
    // surface controller. The isolated avatar test only starts the IPC router,
    // so supply the multi-window defaults before any renderer can block on them.
    const { CHAT_ACTION_CHANNELS, SAME_WINDOW_CHAT_CHANNELS, PET_CHANNELS, DESKTOP_RUNTIME_CHANNELS,
            WS_PROXY_CHANNELS, TUTORIAL_OVERLAY_CHANNELS } = require(path.join(pc,'src/ipc-channels'));
    let proxyEpoch = 0;
    ipcMain.on(SAME_WINDOW_CHAT_CHANNELS.STATE, event => { event.returnValue = { enabled: false }; });
    ipcMain.on(PET_CHANNELS.CAT_RESOURCE_GROUP_GET, event => { event.returnValue = { group: 'dev_neko' }; });
    ipcMain.on(DESKTOP_RUNTIME_CHANNELS.GET_ID, event => { event.returnValue = 'avatar-acceptance'; });
    ipcMain.on(WS_PROXY_CHANNELS.NEXT_SESSION_EPOCH, event => { event.returnValue = ++proxyEpoch; });
    ipcMain.on(TUTORIAL_OVERLAY_CHANNELS.GET_CAPABILITIES_SYNC, event => { event.returnValue = { supported: false }; });
    const manualCrop = process.env.NEKO_AVATAR_SCENARIO === 'manual-crop';
    const previewRequests = [];
    if (manualCrop) {
      ipcMain.on(CHAT_ACTION_CHANNELS.AVATAR_PREVIEW, event => previewRequests.push(event.sender.id));
    }
    const compact = await makeWindow('chat','compact-chat','persist:neko-avatar-compact-acceptance');
    const full = await makeWindow('fullChat','full-chat','persist:neko-full-chat');
    // Both preloads request one thumbnail on startup. Observe those requests
    // before the Pet is ready so that their delayed delivery is deterministic.
    if (manualCrop) {
      const deadline = Date.now() + 15000;
      while (previewRequests.length < 2 && Date.now() < deadline) await pause(50);
      assert.deepEqual(previewRequests.slice().sort(), [compact.webContents.id, full.webContents.id].sort());
    }
    const pet = await makeWindow('pet','pet','persist:neko-avatar-pet-acceptance');
    if (manualCrop) {
      await verifyManualCrop(pet, [[compact, '/chat'], [full, '/chat_full']], CHAT_ACTION_CHANNELS.AVATAR_PREVIEW_RESULT);
      assert.equal(previewRequests.length, 2, 'manual capture must not initiate a thumbnail request');
      await verifyThumbnailOnlyChat(compact, '/chat', CHAT_ACTION_CHANNELS.AVATAR_PREVIEW_RESULT);
      await verifyThumbnailOnlyChat(full, '/chat_full', CHAT_ACTION_CHANNELS.AVATAR_PREVIEW_RESULT);
      assert.deepEqual(previewRequests.slice(2), [compact.webContents.id, full.webContents.id]);
      return await finishAcceptance();
    }
    const web = await makeWindow('web',null,'persist:neko-avatar-web-acceptance');
    await evaluate(web, 'document.getElementById("avatarPreviewButton").click()');
    await until(web, '!document.getElementById("chat-avatar-preview-popup").hidden', 'ordinary web trigger opens popup without a model');
    await evaluate(web, 'appChatAvatar.hidePopup()');
    evidence.push('ordinary web mode with no PC preload opens the real upload popup without model readiness');
    await until(compact, '__acceptanceSocket.readyState===WebSocket.OPEN', 'compact proxy open');
    await until(full, '__acceptanceSocket.readyState===WebSocket.OPEN', 'full proxy open');
    evidence.push('real pet/compact/full preloads, IPC router and distinct session partitions');
    await choose(compact,32,32);
    const smallBounds=await evaluate(compact,'(()=>{const image=document.getElementById("avatar-cropper-img").getBoundingClientRect(), box=document.getElementById("avatar-cropper-box").getBoundingClientRect(); return {image:{width:image.width,height:image.height},box:{width:box.width,height:box.height}}})()');
    assert.ok(smallBounds.box.width <= smallBounds.image.width+1 && smallBounds.box.height <= smallBounds.image.height+1, JSON.stringify(smallBounds));
    await cropAndSave(compact);
    const saved = await evaluate(compact,'appChatAvatarState.getRecord()');
    assert.equal(await evaluate(compact,'document.getElementById("chat-avatar-preview-note").hidden'),true,'custom display hides stale model error note');
    compact.showInactive();
    await until(compact,'Number(getComputedStyle(document.getElementById("chat-avatar-preview-popup")).opacity)===1','saved popup finishes opening');
    await evaluate(compact,'new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))');
    fs.writeFileSync(path.join(process.env.NEKO_AVATAR_PROFILE,'saved-avatar.png'),(await compact.webContents.capturePage()).toPNG());
    compact.hide();
    await until(full,'appChatAvatarState.getRecord()?.revision==='+JSON.stringify(saved.revision),'hidden full receives real notification');
    assert.equal(full.isVisible(),false);
    const alpha=await evaluate(full,'(async()=>{const img=new Image();img.src=appChatAvatarState.getDataUrl();await img.decode();const canvas=document.createElement("canvas");canvas.width=canvas.height=320;const ctx=canvas.getContext("2d");ctx.drawImage(img,0,0);return {alpha:ctx.getImageData(0,0,1,1).data[3],width:img.width,height:img.height};})()');
    assert.deepEqual(alpha,{alpha:0,width:320,height:320});
    evidence.push('32px transparent upload/crop/save persists PNG320 and reaches hidden full window over real IPC');
    const modelOnly=await evaluate(compact,'({cached:appChatAvatar.getCachedPreview(),modelEvents:__modelEvents.filter(e=>e.dataUrl===appChatAvatarState.getDataUrl()).length})');
    assert.equal(modelOnly.modelEvents,0);
    assert.notEqual(modelOnly.cached?.dataUrl,saved.data_url);
    evidence.push('custom avatar does not enter model cache or model update broadcast');
    const priority=await evaluate(compact,'(()=>{const canvas=document.createElement("canvas");canvas.width=canvas.height=8;const model=canvas.toDataURL();appChatAvatar.setExternalAvatar(model,"live2d");const customWins=appChatAvatar.getCurrentAvatarDataUrl()===appChatAvatarState.getDataUrl();appChatAvatar.setTutorialAvatarOverride(model,"live2d");const tutorialWins=appChatAvatar.getCurrentAvatarDataUrl()===model;appChatAvatar.clearTutorialAvatarOverride();return {customWins,tutorialWins,restored:appChatAvatar.getCurrentAvatarDataUrl()===appChatAvatarState.getDataUrl(),modelKept:appChatAvatar.getCachedPreview().dataUrl===model};})()');
    assert.deepEqual(priority,{customWins:true,tutorialWins:true,restored:true,modelKept:true});
    evidence.push('tutorial override wins temporarily; model refresh preserves custom display and model-only cache');
    console.log('NEKO_AVATAR_RESTART_REQUEST');
    const restartMarker = path.join(process.env.NEKO_AVATAR_PROFILE,'backend-restarted');
    const restartDeadline = Date.now()+30000;
    while (!fs.existsSync(restartMarker) && Date.now()<restartDeadline) await pause(50);
    assert.ok(fs.existsSync(restartMarker),'backend restart acknowledgement');
    await evaluate(compact,'__connectAcceptance()');
    await evaluate(full,'__connectAcceptance()');
    await evaluate(pet,'__connectAcceptance()');
    await evaluate(web,'__connectAcceptance()');
    await evaluate(full,'appChatAvatarState.refresh("backend-restart")');
    assert.equal(await evaluate(full,'appChatAvatarState.getRecord().revision'),saved.revision);
    evidence.push('real backend process restart retains UID record and version on disk');
    await compact.reload();
    await full.reload();
    await web.reload();
    await until(compact,'appChatAvatarState.getRecord()?.revision==='+JSON.stringify(saved.revision),'compact reconstruction after backend CSRF rotation');
    await until(full,'appChatAvatarState.getRecord()?.revision==='+JSON.stringify(saved.revision),'full reconstruction reads persisted avatar');
    await until(compact, '__acceptanceSocket.readyState===WebSocket.OPEN', 'reloaded compact proxy open');
    await until(full, '__acceptanceSocket.readyState===WebSocket.OPEN', 'reloaded full proxy open');
    evidence.push('window recreation restores backend record across session partition');
    await evaluate(compact,'window.__oldBinding=appChatAvatarState.captureEdit();window.__oldUrl=appChatAvatarState.getDataUrl()');
    await evaluate(full,'appChatAvatarState.restore()');
    await until(compact,'appChatAvatarState.getRecord()?.data_url===null && appChatAvatarState.getRecord()?.revision!=="0"','restore tombstone sync');
    assert.equal(await evaluate(compact,'document.getElementById("chat-avatar-preview-note").hidden'),false,'restoring model display restores its note');
    const conflict=await evaluate(compact,'(async()=>{const blob=await(await fetch(__oldUrl)).blob();try{await appChatAvatarState.save(blob,__oldBinding);return "unexpected-success";}catch(e){return e.code;}})()');
    assert.equal(conflict,'chat_avatar_conflict');
    evidence.push('restore writes a new version and prevents stale-window resurrection');
    await choose(compact,4000,100);
    const skinny=await evaluate(compact,'(()=>{const image=document.getElementById("avatar-cropper-img").getBoundingClientRect(),box=document.getElementById("avatar-cropper-box").getBoundingClientRect();return {imageHeight:image.height,boxHeight:box.height};})()');
    assert.ok(skinny.boxHeight<=skinny.imageHeight+1,JSON.stringify(skinny));
    await evaluate(compact,'appChatAvatar.hidePopup()');
    assert.equal(await evaluate(compact,'appChatAvatarState.getDataUrl()'),'');
    evidence.push('extreme aspect ratio crop stays bounded; closing cancels candidate');
    await evaluate(full,'appChatAvatarState.beginCharacterSwitch(10); appChatAvatarState.commitCharacterSwitch(10,{uid:'+JSON.stringify(B)+',name:"B"})');
    await until(full,'appChatAvatarState.getIdentity()?.uid==='+JSON.stringify(B)+' && !!appChatAvatarState.getRecord()','same model B identity');
    assert.equal(await evaluate(full,'appChatAvatarState.getDataUrl()'),'');
    await evaluate(full,'appChatAvatarState.beginCharacterSwitch(11);appChatAvatarState.rollbackCharacterSwitch(11)');
    assert.equal(await evaluate(full,'appChatAvatarState.getIdentity().uid'),B);
    evidence.push('same-model role switch and failed-switch rollback preserve UID ownership');
    await evaluate(web,'appChatAvatarState.setIdentity({uid:'+JSON.stringify(B)+',name:"B"})');
    await evaluate(web,'(async()=>{appChatAvatar.showPopup(document.getElementById("avatarPreviewButton"));const canvas=document.createElement("canvas");canvas.width=80;canvas.height=40;const jpeg=new Uint8Array(await(await new Promise(resolve=>canvas.toBlob(resolve,"image/jpeg"))).arrayBuffer());const exif=Uint8Array.from([255,225,0,34,69,120,105,102,0,0,73,73,42,0,8,0,0,0,1,0,18,1,3,0,1,0,0,0,6,0,0,0,0,0,0,0]);const file=new File([jpeg.slice(0,2),exif,jpeg.slice(2)],"rotated.jpg",{type:"image/jpeg"});const input=document.getElementById("chat-avatar-file-input"),dt=new DataTransfer();dt.items.add(file);input.files=dt.files;input.dispatchEvent(new Event("change",{bubbles:true}));})()');
    await until(web,'document.getElementById("chat-avatar-preview-popup").classList.contains("is-cropping")','web JPEG crop opens');
    assert.deepEqual(await evaluate(web,'(()=>{const img=document.getElementById("avatar-cropper-img");return {width:img.naturalWidth,height:img.naturalHeight};})()'),{width:40,height:80});
    await cropAndSave(web);
    const webSaved=await evaluate(web,'appChatAvatarState.getRecord()');
    await until(full,'appChatAvatarState.getRecord()?.revision==='+JSON.stringify(webSaved.revision),'web upload reaches native window');
    await evaluate(web,'appChatAvatarEditor.chooseFile(new File([Uint8Array.from([137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,0,0,0,32,0,0,0,32])],"broken.png",{type:"image/png"}))');
    assert.equal(await evaluate(web,'appChatAvatarEditor.getState().status'),'invalidImage');
    assert.equal(await evaluate(web,'appChatAvatarState.getRecord().revision'),webSaved.revision);
    await choose(web,32,32);
    web.webContents.sendInputEvent({type:'keyDown',keyCode:'Escape'});
    web.webContents.sendInputEvent({type:'keyUp',keyCode:'Escape'});
    await until(web,'!appChatAvatarEditor.getState().editing','native Escape cancels web draft');
    assert.equal(await evaluate(web,'appChatAvatarState.getRecord().revision'),webSaved.revision);
    evidence.push('ordinary web JPEG upload honors EXIF6 and synchronizes with native chat; corrupt PNG and Escape preserve confirmed avatar');
    await choose(web,32,32);
    await evaluate(web,'document.getElementById("avatar-cropper-save").click()');
    await until(web,'appChatAvatarEditor.getState().ready','review cancellation candidate ready');
    const cancelledBeforeSend=await evaluate(web,'(async()=>{const before=appChatAvatarState.getRecord().revision;const security=nekoLocalMutationSecurity, original=security.getMutationHeaders;const headers=await original.call(security);let release;security.getMutationHeaders=()=>new Promise(resolve=>release=resolve);try{const saving=appChatAvatar.saveCustomAvatar();appChatAvatar.hidePopup();release(headers);await saving;const confirmed=await appChatAvatarState.refresh("cancel-before-send");return confirmed.revision===before;}finally{security.getMutationHeaders=original;}})()');
    assert.equal(cancelledBeforeSend,true,'closing while credentials are pending must not publish the draft');
    evidence.push('native renderer closing during credential preparation cancels the unsubmitted save and preserves the backend revision');
    await finishAcceptance();
  } catch(error) {console.error(error.stack);app.exit(1);}
});
setTimeout(()=>{console.error('Native acceptance deadline');app.exit(9);},90000);
`;
}

const nativeOptions = { skip: process.env.NEKO_RUN_CHAT_AVATAR_ELECTRON !== '1', timeout: 150000 };
test('native avatar upload, disk persistence and hidden Electron window synchronization',
  nativeOptions, () => runNativeAcceptance('upload'));
test('native manual avatar crop rejects oversized sources and recovers in both chat windows',
  nativeOptions, () => runNativeAcceptance('manual-crop'));

async function runNativeAcceptance(scenario) {
  const pc = process.env.NEKO_PC_ROOT || path.resolve(root, '../N.E.K.O.-PC');
  const electron = require(path.join(pc, 'node_modules/electron'));
  for (const file of ['neko-chat-shell.iife.js', 'init.js']) {
    assert.ok(fs.existsSync(path.join(root, 'static/dist/app-shell', file)),
      'Build the WebSocket host with npm --prefix frontend/app-shell run build before native acceptance');
  }
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-chat-avatar-acceptance-'));
  fs.mkdirSync(path.join(temp, 'profile'));
  const port = await freePort();
  const base = `http://127.0.0.1:${port}`;
  const env = {...process.env};
  delete env.ELECTRON_RUN_AS_NODE;
  for (const key of Object.keys(env)) if (key.startsWith('NEKO_STORAGE_')) delete env[key];
  env.NEKO_AVATAR_SCENARIO = scenario;
  env.NEKO_AVATAR_ACCEPTANCE_ROOT=path.join(temp,'backend');
  const promptLocale = await startPromptLocaleServer();
  const serverEnv = {...env, NEKO_MEMORY_SERVER_PORT: String(promptLocale.address().port)};
  let logs = '';
  let server;
  function startServer() {
    server=spawn('uv',['run','--no-sync','python','tests/support/chat_avatar_electron_server.py',String(port)],{
      cwd:root,env:serverEnv,windowsHide:true,stdio:['ignore','pipe','pipe'],
    });
    server.stdout.on('data',chunk=>{logs+=chunk;});
    server.stderr.on('data',chunk=>{logs+=chunk;});
  }
  async function stopServer() {
    if (!server || server.exitCode!==null) return;
    await fetch(base+'/acceptance-shutdown',{method:'POST',signal:AbortSignal.timeout(3000)}).catch(()=>{});
    await waitUntil(()=>server.exitCode!==null,7000).catch(()=>server.kill());
  }
  try {
    startServer();
    await waitUntil(async()=> (await fetch(base+'/acceptance-ready')).ok);
    const main = path.join(temp, 'main.cjs');
    fs.writeFileSync(main, electronMain());
    const result = await new Promise((resolve, reject) => {
      let output = '';
      let restarting=false;
      const child = spawn(electron, [main], {cwd:root,windowsHide:true,
        env:{...env,NEKO_PC_ROOT:pc,NEKO_AVATAR_PROFILE:path.join(temp,'profile'),NEKO_AVATAR_BASE:base},
        stdio:['ignore','pipe','pipe']});
      child.stdout.on('data', chunk => {
        output += chunk;
        if (!restarting && output.includes('NEKO_AVATAR_RESTART_REQUEST')) {
          restarting=true;
          (async()=>{
            await stopServer();startServer();
            await waitUntil(async()=>(await fetch(base+'/acceptance-ready')).ok);
            fs.writeFileSync(path.join(temp,'profile','backend-restarted'),'ready');
          })().catch(error=>{output+='\nRestart failure '+error.stack;child.kill();});
        }
      });
      child.stderr.on('data', chunk => {output += chunk;});
      child.once('error', reject);
      child.once('exit', code => resolve({code,output}));
    });
    fs.writeFileSync(path.join(temp,'acceptance.log'),result.output+'\nBACKEND\n'+logs);
    assert.equal(result.code,0,result.output+'\nBACKEND\n'+logs);
    const line=result.output.split(/\r?\n/).find(item=>item.startsWith('NEKO_CHAT_AVATAR_ACCEPTANCE '));
    assert.ok(line,result.output);
    console.log(line);
    console.log('Native acceptance artifacts: '+temp);
  } finally {
    await stopServer();
    await new Promise(resolve => promptLocale.close(resolve));
  }
}
