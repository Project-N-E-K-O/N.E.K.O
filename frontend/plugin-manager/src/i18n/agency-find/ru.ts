import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    close: 'Больше не искать',
    said: 'В сказанном',
    older: 'Искать раньше',
    reading: 'Просматриваю более ранние слова',
    morePlaces: 'ещё {count} место | ещё {count} места | ещё {count} мест',
    from: { user: 'Вы: ', character: 'Передано: ', familiar: 'Другой фамильяр: ', schedule: 'По расписанию: ', host: 'NekoPower: ' },
  },
  pin: { group: 'Закреплённые', on: 'Закрепить сверху', off: 'Открепить' },
  notice: {
    entry: 'Сообщать, когда закончит любой',
    isOn: 'Вкл.',
    isOff: 'Выкл.',
    ask: 'Сообщить, когда будет готово?',
    yes: 'Сообщить',
    no: 'Не нужно',
    blocked: 'Система не разрешает',
    over: { done: '{name}: всё готово', failed: '{name}: не получилось', stuck: '{name}: застрял на месте', changes: '{name}: есть изменения, взгляните' },
  },
}

export default messages
