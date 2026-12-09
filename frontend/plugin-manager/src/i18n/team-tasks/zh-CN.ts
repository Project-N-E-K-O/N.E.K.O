import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: '任务清单',
  whose: '{name}的队伍',
  now: '现在的清单',
  updated: '{time} 更新',
  replaying: '回放停在 {time}：下面是现在的清单，不是那一刻的',
  close: '收起',
  empty: '清单还是空的：老大和队员都还没往里写',
  unreadable: '现在读不到这份清单',
  more: '还有 {count} 块没列出',
  summary: '共 {count} 块 · {doing} 块在做 · {done} 块做完',
  summaryStuck: '共 {count} 块 · {doing} 块在做 · {done} 块做完 · {stuck} 块停在半路',
  nobody: '还没人认领',
  waitsFor: '等 {ids} 做完',
  ready: '可以开始',
  brief: '交代',
  briefCut: '交代太长，只显示了前面一部分',
  statuses: { pending: '没开始', in_progress: '在做', completed: '做完了' },
  states: { landed: '合回了', blocked: '卡住了', failed: '没办成', stopped: '被叫停了' },
  briefsNow: '交代取自现在的清单',
  briefsGone: '这一轮已经过去，清单上现在是别的事，交代不再显示',
  noTask: '清单上没有它的条目',
  writes: '改文件',
  only: '只看这支队伍',
}

export default messages
