import type { FindMessages } from './en-US'

const messages: FindMessages = {
  find: {
    said: 'No que foi dito',
    older: 'Procurar mais atrás',
    reading: 'Ainda lendo o que foi dito antes',
    morePlaces: 'mais 1 lugar | mais {count} lugares',
    from: { user: 'Você: ', character: 'Repassado: ', familiar: 'Outro familiar: ', schedule: 'Agendado: ', host: 'NekoPower: ' },
  },
  pin: { group: 'Fixados', on: 'Fixar no topo', off: 'Desafixar' },
  notice: {
    entry: 'Avisar quando terminar',
    ask: 'Quer que eu avise quando terminar?',
    yes: 'Sim, avise',
    no: 'Não, obrigado',
    blocked: 'O sistema não permite',
    over: { done: '{name} terminou', failed: '{name} não conseguiu', stuck: '{name} travou' },
  },
}

export default messages
