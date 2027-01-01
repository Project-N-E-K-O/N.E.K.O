'use strict';
const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('smokeIsolation',{
  sandbox:process.sandboxed===true,isolated:process.contextIsolated===true
});
if(location.pathname==='/settings'){
  contextBridge.exposeInMainWorld('nekoDesktopSettings',{
    getSnapshot:()=>ipcRenderer.invoke('prefs-read'),
    applyPatch:(key,value)=>ipcRenderer.invoke('prefs-write',key,value),
    onChanged(fn){const changed=(_,value)=>fn(value);ipcRenderer.on('prefs-changed',changed);
      return ()=>ipcRenderer.removeListener('prefs-changed',changed)}
  });
}else{
  contextBridge.exposeInMainWorld('nekoElectronIcebreakerBridge',{
    send(data){ipcRenderer.send('ice',data)}
  });
  ipcRenderer.on('ice',(_,data)=>window.dispatchEvent(new CustomEvent('neko:electron-icebreaker-bridge',{detail:data})));
}
