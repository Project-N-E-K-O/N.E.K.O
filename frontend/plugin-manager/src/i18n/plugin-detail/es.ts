import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: 'En esta página',
  notFoundBack: 'Volver a los plugins',
  sections: { intro: 'Acerca de', settings: 'Ajustes', models: 'Modelos', diagnose: 'Diagnóstico' },
  source: { title: 'Origen', installedOn: 'Instalado el {date}' },
  update: { text: 'Hay una versión nueva: {version}', go: 'Actualizar' },
  side: { label: 'Qué ver', detail: 'Detalles', unsaved: 'Hay cambios sin guardar' },
  panel: { enlarge: 'Ampliar', off: 'No está en ejecución. Actívalo para ver su panel.', turnOn: 'Activar' },
  menu: {
    label: 'Más',
    profileNow: 'Usando «{name}»',
    autoStart: 'Iniciar con N.E.K.O',
    autoStartOn: '{name} se iniciará con N.E.K.O a partir de ahora',
    autoStartOff: '{name} no se iniciará solo la próxima vez; por ahora sigue funcionando',
    autoStartProject: 'No disponible para proyectos del banco de trabajo',
    autoStartHeld: 'Esperando tu aprobación',
    autoStartDisabled: 'También habilita el complemento',
    on: 'Activado',
    off: 'Desactivado',
    uninstall: 'Desinstalar',
    exported: '{name} exportado',
  },
  settings: {
    changed: '{count} cambio | {count} cambios',
    notSaved: 'sin guardar',
    undo: 'Deshacer',
    save: 'Guardar',
    saveReload: 'Guardar y recargar',
    pendingApply: 'Guardado. Se aplica tras recargar',
    reloadNow: 'Recargar ahora',
    barLabel: 'Cambios en los ajustes',
    editingProfile: 'Estás editando el perfil «{name}»; el que se usa es «{active}».',
    profileInUse: 'En uso',
  },
  permissions: {
    lead: 'Un cambio se aplica desde la siguiente llamada',
    reconcile: 'Declarado y detectado',
    reconcileHint: 'Lo que declara el plugin, junto a lo que encontró un análisis de su código',
  },
  diagnose: {
    title: 'Diagnóstico del plugin',
    lead: 'Consulta esto cuando el plugin no responda o se comporte mal',
    where: 'Se abren en el centro de desarrollo',
    pick: 'Elige un plugin',
    detail: 'Detalles del plugin',
    tabs: { logs: 'Registros', entries: 'Puntos de entrada', metrics: 'Rendimiento', manifest: 'Manifiesto', info: 'Información básica' },
  },
  overview: {
    more: 'y {count} más',
    showMore: 'Mostrar más',
  },
}

export default messages
