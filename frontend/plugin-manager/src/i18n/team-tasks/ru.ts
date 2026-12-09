import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: 'Список задач',
  whose: 'Команда {name}',
  now: 'Как сейчас',
  updated: 'обновлён в {time}',
  replaying: 'Повтор остановлен на {time}: ниже список таким, какой он сейчас, а не каким был тогда',
  close: 'Свернуть',
  empty: 'Пока пусто: ни вожак, ни команда ещё ничего не записали',
  unreadable: 'Сейчас список прочитать не удаётся',
  more: 'Ещё {count} не показано',
  summary: 'Всего {count} · в работе {doing} · готово {done}',
  summaryStuck: 'Всего {count} · в работе {doing} · готово {done} · остановились на полпути {stuck}',
  nobody: 'Пока никто не взял',
  waitsFor: 'Ждёт {ids}',
  ready: 'Можно начинать',
  brief: 'Поручение',
  briefCut: 'Поручение длинное: показано только начало',
  statuses: { pending: 'Не начата', in_progress: 'В работе', completed: 'Готово' },
  states: { landed: 'Слито', blocked: 'Застряло', failed: 'Не получилось', stopped: 'Остановлено' },
  briefsNow: 'Поручения взяты из списка в его нынешнем виде',
  briefsGone: 'Тот круг закончился, и в списке теперь другая работа, поэтому поручения не показаны',
  noTask: 'В списке нет его задач',
  writes: 'меняет файлы',
  only: 'Только эта команда',
}

export default messages
