import type { DevCenterMessages } from './en-US'

const messages: DevCenterMessages = {
  groups: { build: '開発', run: '実行', connect: '接続' },
  rows: {
    forge: { title: 'プラグイン工房', line: 'テンプレートから作り始めて、直しながら試せます' },
    packages: { title: 'パッケージ作成', line: 'インストール用のパッケージにして、配る前に確かめます' },
    feedback: { title: '自分のフィードバック', line: 'マーケットで受け取ったフィードバックと返信' },
    runs: { title: '実行履歴', line: 'プラグインが呼ばれるたびの経過' },
    logs: { title: 'サーバーログ', line: 'プラグインサービスのログを一行ずつ' },
    overview: { title: '概要', line: 'プラグインサービスの状態と、各プラグインの使用量' },
    runtimeScheduler: { title: 'ランタイムとテナント', line: '共有プール、オンデマンド待機、開発者診断' },
    models: { title: 'モデルスロット', line: 'プラグインと使い魔が使えるモデル接続' },
    mcp: { title: 'MCP サービス', line: '外部のツールサービスをつなぎます' },
    runtime: { title: '第二ランタイム', line: '選んで使えるもう一つのランタイムと、その付属プラグイン' },
    adapter: { title: 'アダプターUI', line: 'アダプタープラグインに付いている画面' },
  },
}

export default messages
