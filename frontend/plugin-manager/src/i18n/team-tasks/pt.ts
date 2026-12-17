import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: 'Lista de tarefas',
  whose: 'A equipe de {name}',
  now: 'Como está agora',
  updated: 'atualizada às {time}',
  replaying: 'A reprodução está em {time}: esta é a lista como está agora, não como estava naquele momento',
  close: 'Ocultar',
  empty: 'Ainda está vazia: nem o chefe nem a equipe escreveram nela',
  unreadable: 'Não é possível ler a lista agora',
  more: 'Mais {count} não exibidas',
  summary: '{count} no total · {doing} em andamento · {done} concluídas',
  summaryStuck: '{count} no total · {doing} em andamento · {done} concluídas · {stuck} pararam no meio',
  nobody: 'Ninguém pegou ainda',
  waitsFor: 'Espera por {ids}',
  ready: 'Pronta para começar',
  brief: 'Instruções',
  briefCut: 'As instruções são longas: só o começo é exibido',
  statuses: { pending: 'Não começada', in_progress: 'Em andamento', completed: 'Concluída' },
  states: { landed: 'Integrada', blocked: 'Travada', failed: 'Falhou', stopped: 'Interrompida' },
  briefsNow: 'Instruções como a lista as tem agora',
  briefsGone: 'Essa rodada acabou e a lista agora tem outro trabalho, então as instruções não são exibidas',
  noTask: 'Não há nada dele na lista',
  writes: 'altera arquivos',
  only: 'Só esta equipe',
}

export default messages
