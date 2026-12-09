import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: '任務清單',
  whose: '{name}的隊伍',
  now: '現在的清單',
  updated: '{time} 更新',
  replaying: '重播停在 {time}：下面是現在的清單，不是那一刻的',
  close: '收起',
  empty: '清單還是空的：老大和隊員都還沒往裡寫',
  unreadable: '現在讀不到這份清單',
  more: '還有 {count} 塊沒列出',
  summary: '共 {count} 塊 · {doing} 塊在做 · {done} 塊做完',
  summaryStuck: '共 {count} 塊 · {doing} 塊在做 · {done} 塊做完 · {stuck} 塊停在半路',
  nobody: '還沒人認領',
  waitsFor: '等 {ids} 做完',
  ready: '可以開始',
  brief: '交代',
  briefCut: '交代太長，只顯示了前面一部分',
  statuses: { pending: '沒開始', in_progress: '在做', completed: '做完了' },
  states: { landed: '合回了', blocked: '卡住了', failed: '沒辦成', stopped: '被叫停了' },
  briefsNow: '交代取自現在的清單',
  briefsGone: '這一輪已經過去，清單上現在是別的事，交代不再顯示',
  noTask: '清單上沒有它的條目',
  writes: '改檔案',
  only: '只看這支隊伍',
}

export default messages
