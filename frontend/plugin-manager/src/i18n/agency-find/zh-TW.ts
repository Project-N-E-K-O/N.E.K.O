import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    close: '不找了',
    said: '說過的話',
    older: '再找更早的',
    reading: '還在翻更早的話',
    morePlaces: '還有 {count} 處',
    from: { user: '你：', character: '她轉交：', familiar: '別的使魔：', schedule: '定時：', host: '喵能力：' },
  },
  pin: { group: '置頂', on: '置頂', off: '取消置頂' },
  notice: {
    entry: '誰辦完了都叫我',
    isOn: '開著',
    isOff: '關著',
    ask: '辦完了要叫你一聲嗎？',
    yes: '叫我',
    no: '不用',
    blocked: '系統沒放行',
    over: { done: '{name}辦完了', failed: '{name}沒辦成', stuck: '{name}卡住了', changes: '{name}有改動等你看' },
  },
}

export default messages
