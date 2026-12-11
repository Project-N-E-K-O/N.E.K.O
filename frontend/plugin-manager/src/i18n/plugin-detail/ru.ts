import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: 'На этой странице',
  notFoundBack: 'Назад к плагинам',
  sections: { intro: 'О плагине', settings: 'Настройки', models: 'Модели', diagnose: 'Диагностика' },
  source: { title: 'Источник', installedOn: 'Установлен {date}' },
  update: { text: 'Доступна новая версия {version}', go: 'Обновить' },
  side: { label: 'Что показать', detail: 'Сведения', unsaved: 'Есть несохранённые изменения' },
  panel: { enlarge: 'Увеличить', off: 'Плагин не запущен. Включите его, чтобы увидеть панель.', turnOn: 'Включить' },
  menu: {
    label: 'Ещё',
    profileNow: 'Используется «{name}»',
    autoStart: 'Запускать вместе с N.E.K.O',
    autoStartOn: '{name} теперь будет запускаться вместе с N.E.K.O',
    autoStartOff: '{name} в следующий раз сам не запустится, сейчас продолжает работать',
    autoStartProject: 'Недоступно для проектов рабочей среды',
    autoStartHeld: 'Ждёт вашего одобрения',
    autoStartDisabled: 'Также включит плагин',
    on: 'Включено',
    off: 'Выключено',
    uninstall: 'Удалить',
    exported: '{name} экспортирован',
  },
  settings: {
    changed: 'Изменено: {count}',
    notSaved: 'не сохранено',
    undo: 'Отменить',
    save: 'Сохранить',
    saveReload: 'Сохранить и перезагрузить',
    pendingApply: 'Сохранено. Вступит в силу после перезагрузки',
    reloadNow: 'Перезагрузить сейчас',
    barLabel: 'Изменения настроек',
    editingProfile: 'Вы редактируете профиль «{name}», используется «{active}».',
    profileInUse: 'Используется',
  },
  permissions: {
    lead: 'Изменение вступит в силу со следующего вызова',
    reconcile: 'Заявлено и найдено',
    reconcileHint: 'Что заявляет плагин и что нашла проверка его кода',
  },
  diagnose: {
    title: 'Диагностика плагина',
    lead: 'Загляните сюда, если плагин не отвечает или ведёт себя странно',
    where: 'Открываются в центре разработчика',
    pick: 'Выберите плагин',
    detail: 'О плагине',
    tabs: { logs: 'Логи', entries: 'Точки входа', metrics: 'Производительность', manifest: 'Манифест', info: 'Основное' },
  },
  overview: {
    more: 'и ещё {count}',
    showMore: 'Показать ещё',
  },
}

export default messages
