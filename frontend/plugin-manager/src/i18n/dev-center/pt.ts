import type { DevCenterMessages } from './en-US'

const messages: DevCenterMessages = {
  groups: { build: 'Desenvolvimento', run: 'Execução', connect: 'Conexões' },
  rows: {
    forge: { title: 'Oficina de plugins', line: 'Comece um plugin a partir de um modelo e teste enquanto edita' },
    packages: { title: 'Empacotamento de plugins', line: 'Gere um pacote instalável e confira antes de compartilhar' },
    feedback: { title: 'Meu feedback', line: 'O feedback e as respostas que você recebeu no mercado' },
    runs: { title: 'Execuções', line: 'O que aconteceu cada vez que um plugin foi chamado' },
    logs: { title: 'Registros do servidor', line: 'O registro do serviço de plugins, linha a linha' },
    overview: { title: 'Visão geral', line: 'Como está o serviço de plugins e quanto cada plugin usa' },
    runtimeScheduler: { title: 'Execução e pools', line: 'Pools compartilhados, espera ativa e diagnóstico' },
    models: { title: 'Slots de modelo', line: 'As conexões de modelo que plugins e familiares podem usar' },
    mcp: { title: 'Serviços MCP', line: 'Conecte serviços de ferramentas externos' },
    runtime: { title: 'Segundo ambiente de execução', line: 'Um ambiente de execução opcional e os plugins que ele traz' },
    adapter: { title: 'UI do adaptador', line: 'A página que um plugin adaptador traz consigo' },
  },
}

export default messages
