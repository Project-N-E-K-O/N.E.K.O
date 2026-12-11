import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: '这一页',
  notFoundBack: '回到插件',
  sections: { intro: '介绍', settings: '设置', models: '模型', diagnose: '诊断' },
  source: { title: '来源', installedOn: '{date} 安装' },
  update: { text: '有新版本 {version}', go: '去更新' },
  side: { label: '看哪一边', detail: '详情', unsaved: '有改动还没保存' },
  panel: { enlarge: '放大查看', off: '它没在运行，打开以后就能看面板。', turnOn: '打开' },
  menu: {
    label: '更多',
    profileNow: '用的是「{name}」',
    autoStart: '开机自动启动',
    autoStartOn: '{name} 以后会随 N.E.K.O 启动',
    autoStartOff: '{name} 下次不会自己启动，这次照常用',
    autoStartProject: '工作台项目不支持',
    autoStartHeld: '等你批准',
    autoStartDisabled: '会一并启用插件',
    on: '开着',
    off: '关着',
    uninstall: '卸载',
    exported: '已导出 {name}',
  },
  settings: {
    changed: '改了 {count} 项',
    notSaved: '还没保存',
    undo: '撤销',
    save: '保存',
    saveReload: '保存并重载',
    pendingApply: '已保存，重载后生效',
    reloadNow: '现在重载',
    barLabel: '设置的改动',
    editingProfile: '正在改的是方案「{name}」，在用的是「{active}」。',
    profileInUse: '在用',
  },
  permissions: {
    lead: '修改后，下次调用时生效',
    reconcile: '声明对账',
    reconcileHint: '插件自己声明的权限，和扫描它的代码发现的',
  },
  diagnose: {
    title: '插件诊断',
    lead: '插件没反应或行为异常时查看',
    where: '都在开发者中心打开',
    pick: '选一个插件',
    detail: '插件详情',
    tabs: { logs: '日志', entries: '入口点', metrics: '性能', manifest: '清单', info: '基本信息' },
  },
  overview: {
    more: '还有 {count} 个',
    showMore: '显示更多',
  },
}

export default messages
