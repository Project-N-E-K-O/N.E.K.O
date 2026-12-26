import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    close: 'Dejar de buscar',
    said: 'En lo que se dijo',
    older: 'Buscar más atrás',
    reading: 'Aún leyendo lo que se dijo antes',
    morePlaces: '1 sitio más | {count} sitios más',
    from: { user: 'Tú: ', character: 'Transmitido: ', familiar: 'Otro familiar: ', schedule: 'Programado: ', host: 'NekoPower: ' },
  },
  pin: { group: 'Fijados', on: 'Fijar arriba', off: 'Dejar de fijar' },
  notice: {
    entry: 'Avísame cuando termine cualquiera',
    isOn: 'Activado',
    isOff: 'Desactivado',
    ask: '¿Te aviso cuando termine?',
    yes: 'Sí, avísame',
    no: 'No, gracias',
    blocked: 'El sistema no lo permite',
    over: { done: '{name} ha terminado', failed: '{name} no lo ha logrado', stuck: '{name} se ha atascado', changes: '{name} ha dejado cambios para revisar' },
  },
}

export default messages
