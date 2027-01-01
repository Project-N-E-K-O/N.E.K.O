'use strict';
// The loopback app supplies the identity. Use PC's real sender/origin checks,
// message router and compact surface state; no synthetic renderer completes a step.
module.exports = async function desktop(ctx) {
    const { from, ipcMain, pet, windows, log, origin, sameWindowChatHost } = ctx;
    const { createChatWindowController, createChatSurfaceCommandController, createChatWindowIpcController } = from('main/chat');
    const registry = from('main/windows/window-surface-registry');
    registry.setKind(pet,'pet');
    const initial=ctx.preset==='full'?'full':'compact';
    const { PET_CHANNELS, DESKTOP_RUNTIME_CHANNELS, WS_PROXY_CHANNELS, TUTORIAL_OVERLAY_CHANNELS } = from('ipc-channels');
    const runtime = from('runtime-capabilities');
    const getWindows = () => windows;
    const chatWindowController = createChatWindowController({initialSurfaceMode:initial,initialMinimized:ctx.preset==='minimized',initialSurfaceOpen:!sameWindowChatHost,
        initialHostAttached:!sameWindowChatHost, runtimeCapabilities:{platform:process.platform,...runtime.resolveRuntimeCapabilities()}});
    sameWindowChatHost?.setSurfaceStateStore(chatWindowController.store);
    let userClosed=false;
    const windowManager = {
        isReactChatUserClosed:()=>userClosed,setReactChatUserClosed:value=>{userClosed=!!value;},
        ...from('window-manager/surface-lease-manager').createSurfaceLeaseManager(),
        getWindows,getPetWindow:()=>pet,getReactChatWindow:()=>windows.chat,getFullChatWindow:()=>windows.fullChat,
        getSubtitleWindow:()=>null, getAgentHudWindow:()=>null,
        getChatWindowControllerSnapshot:()=>chatWindowController.getSnapshot(),
        isSameWindowChatEnabled:()=>!!sameWindowChatHost,
        getSameWindowChatHostWindows:()=>sameWindowChatHost?.getExtraHostWindows() || [],
    };
    Object.assign(ctx,{windowManager,chatWindowController,surfaceStateStore:chatWindowController.store});
    const off=()=>false;
    const router=from('ipc-router');
    const avatar = from('main/avatar/avatar-tool-surface-controller').createAvatarToolSurfaceController({
        ipcRouter:router,windowManager,chatWindowController,
        isWantHidden:registry.isWantHidden,
        resetAvatarToolHostForSurfaceTransition:()=>{},avatarToolVisualOverlayService:{stop(){}},
    });
    ctx.selected=avatar.getSelectedChatSurfaceMode;
    function ensureReactChatWindow(options={}) {
        const {reason='chat-open'}=options;
        if (sameWindowChatHost && windows.chat && !windows.chat.isOpen() && ctx.selected()==='compact') {
            // Programmatic dismissal retains the view. Use the actual PC
            // reopen path, including its opacity, pointer, and WS recovery.
            return startup.ensureReactChatWindow(options);
        }
        const win=ctx.ensureCompact();
        if(ctx.selected()!=='compact'){
            if(windows.fullChat) registry.setWantHidden(windows.fullChat,true);
            registry.setWantHidden(win,false);
            avatar.selectChatSurfaceMode('compact',reason,win);
        }
        return win;
    }
    function showFullChatWindow() {
        if(!windows.fullChat)return null;
        if(windows.chat)registry.setWantHidden(windows.chat,true);
        registry.setWantHidden(windows.fullChat,false);
        return windows.fullChat;
    }
    const options={
        closeAvatarToolSurface:avatar.closeAvatarToolSurface,sendCompactChatUnavailableStateToPet:()=>{},
        cancelPendingCompactChatBallTransitions:()=>{},forceReleaseCompactChatBallDrag:()=>{},teardownCompactChatBallWindow:()=>{},
        ...ctx, getOriginalUrl:()=>origin, getAppConfig:()=>({chatSurfaceMode:initial}),
        guardStorageStartupGate:off,isHideAllUIHiddenActive:off,isLinuxWaylandRuntime:off,
        isStorageStartupBlocked:off,getIsStreamerMode:off, getSelectedChatSurfaceMode:ctx.selected,
        sameWindowChatHost:sameWindowChatHost || {enabled:false,getSurface:()=>null},
        ensureReactChatWindow,selectChatSurfaceMode:avatar.selectChatSurfaceMode,
    };
    router.setupIPCRouter({getWindows,getChatHistoryBackendUrl:()=>origin,log});
    ctx.pointer = await require('./pointer.cjs').register(ctx);
    options.setWindowIgnoreMouseEvents=ctx.pointer.setWindowIgnoreMouseEvents;
    const startup=from('main/windows/chat-startup-controller').createChatStartupController({
        ...options,
        onCompactChatSurfaceActivated:(reason,win)=>avatar.selectChatSurfaceMode('compact',reason,win),
    },{isStorageStartupBlocked:off,isPetReadyForStartupSatellites:()=>true});
    const host=createChatWindowIpcController(options);
    host.registerIpc();
    const controller=createChatSurfaceCommandController({...options,hideReactChatFromMain:host.hideReactChatFromMain});
    controller.registerIpc();
    ctx.surface=controller;
    ctx.bindInitialChat = win => {
        registry.setKind(win,'reactChat');
        if (win===windows.fullChat) registry.setFullChatSurface(win,true);
        avatar.selectChatSurfaceMode(initial,'startup',win);
    };
    if (windows.chat || windows.fullChat) ctx.bindInitialChat(windows.chat || windows.fullChat);
    const { createTutorialChatSurfaceTakeover, createTutorialOverlayRelay } = from('main/tutorial');
    const { CHAT_SURFACE_CHANNELS } = from('ipc-channels');
    const takeover = createTutorialChatSurfaceTakeover({
        ...options,
        ensureCompactChatWindow:options.ensureReactChatWindow,
        getConfiguredChatSurfaceMode:()=>initial,showFullChatWindow,
        getFullChatWindow:windowManager.getFullChatWindow,
        getIsCompactChatUserClosed:windowManager.isReactChatUserClosed,
        getIsCompactChatMinimized:()=>chatWindowController.getSnapshot().compactPresentation?.startsWith('minimized'),
        hideCompactChatWindow:()=>windows.chat?.hide(),
        restoreClosedCompactChatWindow:()=>host.hideReactChatFromMain({userClosed:true,reason:'tutorial-closed-compact-restore'}),
        restoreMinimizedCompactChatWindow:()=>{
            windows.chat.webContents.send(CHAT_SURFACE_CHANNELS.SET_MODE,{mode:'minimized',source:'tutorial-restore'});
            return true;
        },
    });
    ctx.takeover=takeover;
    ctx.overlay=createTutorialOverlayRelay({...options,TUTORIAL_OVERLAY_CHANNELS,
        tutorialChatSurfaceTakeover:takeover,
        tutorialEscapeGuard:{start:()=>{},stop:()=>{}},
        systemCursorVisibilityService:{setHidden:()=>{}},
    });
    ctx.overlay.registerIpc();
    ctx.report.relay=[];
    for (const key of ['RELAY_TO_CHAT','RELAY_TO_PET']) {
        ipcMain.on(TUTORIAL_OVERLAY_CHANNELS[key],(_event,payload)=>{
            if(typeof payload?.action==='string'&&payload.action.startsWith('yui_guide_')){
                ctx.report.relay.push({key,action:payload.action,ready:payload.ready});
            }
        });
    }

    // No persistent system settings, native overlay, tray, or auxiliary services.
    let epoch=0;
    const sync=(channel,get)=>{
        if (!ipcMain.listenerCount(channel)) ipcMain.on(channel,event=>{event.returnValue=get();});
    };
    sync(PET_CHANNELS.CAT_RESOURCE_GROUP_GET,()=>({group:'dev_neko'}));
    sync(DESKTOP_RUNTIME_CHANNELS.GET_ID,()=>require('node:path').basename(ctx.profile));
    sync(WS_PROXY_CHANNELS.NEXT_SESSION_EPOCH,()=>++epoch);
    sync(TUTORIAL_OVERLAY_CHANNELS.GET_CAPABILITIES_SYNC,()=>({supported:false}));
    for (const key of ['get-hotkey-config','neko:tutorial-overlay:clear','neko:social-invitations-get','neko:voice-enrollment:register',
        'set-selected-screen-source','neko:compact-chat-ball-recovery-state','neko:pet-power-save-crop-config-request',
        'neko:autostart:get-status','neko:read-activity-signal']) {
        ipcMain.handle(key,()=>({ok:false,enabled:false,available:false}));
    }
    ipcMain.handle('get-dark-mode',off);
    ipcMain.handle('set-dark-mode',(_,value)=>!!value);
};
