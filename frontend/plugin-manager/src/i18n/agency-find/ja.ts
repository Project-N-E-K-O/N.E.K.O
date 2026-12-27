import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    close: '探すのをやめる',
    said: '話した内容',
    older: 'もっと前を探す',
    reading: 'もっと前の話を読んでいます',
    morePlaces: 'ほかに {count} か所',
    from: { user: 'あなた：', character: '取り次ぎ：', familiar: 'ほかの使い魔：', schedule: '定時：', host: 'にゃんパワー：' },
  },
  pin: { group: 'ピン留め', on: '上に固定', off: '固定を外す' },
  notice: {
    entry: 'だれが終わっても知らせる',
    isOn: 'オン',
    isOff: 'オフ',
    ask: '終わったらお知らせしましょうか？',
    yes: '知らせて',
    no: 'いいえ',
    blocked: 'システムが許可していません',
    over: { done: '{name}が終わりました', failed: '{name}はうまくいきませんでした', stuck: '{name}が行き詰まっています', changes: '{name}の変更が確認を待っています' },
  },
}

export default messages
