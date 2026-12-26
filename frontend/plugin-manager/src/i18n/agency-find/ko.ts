import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    close: '그만 찾기',
    said: '나눈 이야기',
    older: '더 이전 것 찾기',
    reading: '더 이전 이야기를 읽는 중',
    morePlaces: '{count}곳 더',
    from: { user: '나: ', character: '전달: ', familiar: '다른 사역마: ', schedule: '예약: ', host: '냥파워: ' },
  },
  pin: { group: '고정됨', on: '맨 위에 고정', off: '고정 해제' },
  notice: {
    entry: '누가 끝나든 알려 주기',
    isOn: '켜짐',
    isOff: '꺼짐',
    ask: '끝나면 알려 드릴까요?',
    yes: '알려 줘',
    no: '괜찮아요',
    blocked: '시스템이 허용하지 않아요',
    over: { done: '{name}: 다 끝났어요', failed: '{name}: 해내지 못했어요', stuck: '{name}: 막혀 있어요', changes: '{name}: 확인할 변경이 있어요' },
  },
}

export default messages
