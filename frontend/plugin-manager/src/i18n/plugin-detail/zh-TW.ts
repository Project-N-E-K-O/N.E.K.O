import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: '本頁內容',
  notFoundBack: '回到外掛',
  sections: { intro: '介紹', settings: '設定', models: '模型', diagnose: '診斷' },
  source: { title: '來源', installedOn: '{date} 安裝' },
  update: { text: '有新版本 {version}', go: '去更新' },
  side: { label: '看哪一邊', detail: '詳情', unsaved: '有變更還沒儲存' },
  panel: { enlarge: '放大檢視', off: '它沒有在執行，開啟後就能看面板。', turnOn: '開啟' },
  menu: {
    label: '更多',
    profileNow: '目前使用「{name}」',
    autoStart: '開機自動啟動',
    autoStartOn: '{name} 之後會隨 N.E.K.O 啟動',
    autoStartOff: '{name} 下次不會自己啟動，這次照常使用',
    autoStartProject: '工作台專案不支援',
    autoStartHeld: '等你批准',
    autoStartDisabled: '會一併啟用外掛',
    on: '開啟',
    off: '關閉',
    uninstall: '解除安裝',
    exported: '已匯出 {name}',
  },
  settings: {
    changed: '改了 {count} 項',
    notSaved: '尚未儲存',
    undo: '復原',
    save: '儲存',
    saveReload: '儲存並重新載入',
    pendingApply: '已儲存，重新載入後生效',
    reloadNow: '立即重新載入',
    barLabel: '設定的變更',
    editingProfile: '正在編輯的是設定方案「{name}」，使用中的是「{active}」。',
    profileInUse: '使用中',
  },
  permissions: {
    lead: '修改後，下次呼叫時生效',
    reconcile: '宣告對帳',
    reconcileHint: '外掛自己宣告的權限，與掃描其程式碼發現的權限',
  },
  diagnose: {
    title: '外掛診斷',
    lead: '外掛沒有反應或行為異常時查看',
    where: '都在開發者中心開啟',
    pick: '選擇一個外掛',
    detail: '外掛詳情',
    tabs: { logs: '日誌', entries: '進入點', metrics: '效能', manifest: '清單', info: '基本資訊' },
  },
  overview: {
    more: '還有 {count} 個',
    showMore: '顯示更多',
  },
}

export default messages
