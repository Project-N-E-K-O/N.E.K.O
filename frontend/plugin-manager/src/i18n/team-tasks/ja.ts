import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: 'タスクリスト',
  whose: '{name}のチーム',
  now: '現在のリスト',
  updated: '{time} 更新',
  replaying: 'リプレイは {time} の時点です：下は現在のリストで、その時点のものではありません',
  close: '閉じる',
  empty: 'まだ空です：ボスもチームもまだ書き込んでいません',
  unreadable: 'いまはこのリストを読めません',
  more: 'ほかに {count} 件あります',
  summary: '全 {count} 件 · 作業中 {doing} 件 · 完了 {done} 件',
  summaryStuck: '全 {count} 件 · 作業中 {doing} 件 · 完了 {done} 件 · 途中で止まった {stuck} 件',
  nobody: 'まだ誰も引き受けていません',
  waitsFor: '{ids} の完了待ち',
  ready: '着手できます',
  brief: '指示',
  briefCut: '指示が長いため、最初の部分だけを表示しています',
  statuses: { pending: '未着手', in_progress: '作業中', completed: '完了' },
  states: { landed: '反映済み', blocked: '行き詰まり', failed: '失敗', stopped: '中止' },
  briefsNow: '指示は現在のリストから表示しています',
  briefsGone: 'この回はもう終わり、リストにはいま別の仕事があるため、指示は表示しません',
  noTask: 'リストにこの使い魔の項目はありません',
  writes: 'ファイルを変更',
  only: 'このチームだけ表示',
}

export default messages
