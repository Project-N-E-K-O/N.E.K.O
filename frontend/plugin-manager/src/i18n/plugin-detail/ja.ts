import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: 'このページ',
  notFoundBack: 'プラグインに戻る',
  sections: { intro: '紹介', settings: '設定', models: 'モデル', diagnose: '診断' },
  source: { title: '入手元', installedOn: '{date} にインストール' },
  update: { text: '新しいバージョン {version} があります', go: '更新する' },
  side: { label: '表示の切り替え', detail: '詳細', unsaved: '保存していない変更があります' },
  panel: { enlarge: '拡大表示', off: '動いていません。オンにするとパネルを見られます。', turnOn: 'オンにする' },
  menu: {
    label: 'その他',
    profileNow: '「{name}」を使用中',
    autoStart: 'N.E.K.O と一緒に起動',
    autoStartOn: '{name} は今後 N.E.K.O と一緒に起動します',
    autoStartOff: '{name} は次回から自動で起動しません。今回はそのまま使えます',
    autoStartProject: 'ワークベンチのプロジェクトは対象外です',
    autoStartHeld: '承認待ち',
    autoStartDisabled: 'プラグインも有効になります',
    on: 'オン',
    off: 'オフ',
    uninstall: 'アンインストール',
    exported: '{name} をエクスポートしました',
  },
  settings: {
    changed: '{count} 件を変更',
    notSaved: '未保存',
    undo: '元に戻す',
    save: '保存',
    saveReload: '保存してリロード',
    pendingApply: '保存しました。リロード後に反映されます',
    reloadNow: '今すぐリロード',
    barLabel: '設定の変更',
    editingProfile: '編集中のプロファイルは「{name}」、使用中は「{active}」です。',
    profileInUse: '使用中',
  },
  permissions: {
    lead: '変更は次回の呼び出しから反映されます',
    reconcile: '宣言の照合',
    reconcileHint: 'プラグインが宣言した権限と、コードのスキャンで見つかった権限',
  },
  diagnose: {
    title: 'プラグイン診断',
    lead: 'プラグインが反応しない、または動作がおかしいときに確認します',
    where: '開発者センターで開きます',
    pick: 'プラグインを選択',
    detail: 'プラグインの詳細',
    tabs: { logs: 'ログ', entries: 'エントリーポイント', metrics: 'パフォーマンス', manifest: 'マニフェスト', info: '基本情報' },
  },
  overview: {
    more: 'ほか {count} 件',
    showMore: 'さらに表示',
  },
}

export default messages
