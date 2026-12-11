import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: 'Nesta página',
  notFoundBack: 'Voltar aos plugins',
  sections: { intro: 'Sobre', settings: 'Configurações', models: 'Modelos', diagnose: 'Diagnóstico' },
  source: { title: 'Origem', installedOn: 'Instalado em {date}' },
  update: { text: 'Há uma nova versão: {version}', go: 'Atualizar' },
  side: { label: 'O que ver', detail: 'Detalhes', unsaved: 'Há alterações não salvas' },
  panel: { enlarge: 'Ampliar', off: 'Não está em execução. Ative-o para ver o painel.', turnOn: 'Ativar' },
  menu: {
    label: 'Mais',
    profileNow: 'Usando “{name}”',
    autoStart: 'Iniciar com o N.E.K.O',
    autoStartOn: '{name} vai iniciar com o N.E.K.O a partir de agora',
    autoStartOff: '{name} não vai iniciar sozinho na próxima vez; por enquanto continua funcionando',
    autoStartProject: 'Indisponível para projetos da bancada',
    autoStartHeld: 'Aguardando sua aprovação',
    autoStartDisabled: 'Também ativa o plugin',
    on: 'Ativado',
    off: 'Desativado',
    uninstall: 'Desinstalar',
    exported: '{name} exportado',
  },
  settings: {
    changed: '{count} alteração | {count} alterações',
    notSaved: 'não salvo',
    undo: 'Desfazer',
    save: 'Salvar',
    saveReload: 'Salvar e recarregar',
    pendingApply: 'Salvo. Vale após recarregar',
    reloadNow: 'Recarregar agora',
    barLabel: 'Alterações nas configurações',
    editingProfile: 'Você está editando o perfil “{name}”; o perfil em uso é “{active}”.',
    profileInUse: 'Em uso',
  },
  permissions: {
    lead: 'Uma alteração vale a partir da próxima chamada',
    reconcile: 'Declarado e detectado',
    reconcileHint: 'O que o plugin declara, ao lado do que uma varredura do código encontrou',
  },
  diagnose: {
    title: 'Diagnóstico do plugin',
    lead: 'Consulte aqui quando o plugin não responder ou se comportar mal',
    where: 'Abrem na central do desenvolvedor',
    pick: 'Escolha um plugin',
    detail: 'Detalhes do plugin',
    tabs: { logs: 'Registros', entries: 'Pontos de entrada', metrics: 'Desempenho', manifest: 'Manifesto', info: 'Informações básicas' },
  },
  overview: {
    more: 'e mais {count}',
    showMore: 'Mostrar mais',
  },
}

export default messages
