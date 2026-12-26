import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    close: '不找了',
    said: '说过的话',
    older: '再找更早的',
    reading: '还在翻更早的话',
    morePlaces: '还有 {count} 处',
    from: { user: '你：', character: '她转交：', familiar: '别的使魔：', schedule: '定时：', host: '喵能力：' },
  },
  pin: { group: '置顶', on: '置顶', off: '取消置顶' },
  notice: {
    entry: '谁办完了都叫我',
    isOn: '开着',
    isOff: '关着',
    ask: '办完了要叫你一声吗？',
    yes: '叫我',
    no: '不用',
    blocked: '系统没放行',
    over: { done: '{name}办完了', failed: '{name}没办成', stuck: '{name}卡住了', changes: '{name}有改动等你看' },
  },
}

export default messages
