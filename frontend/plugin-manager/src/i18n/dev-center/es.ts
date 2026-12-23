import type { DevCenterMessages } from './en-US'

const messages: DevCenterMessages = {
  groups: { build: 'Desarrollo', run: 'Ejecución', connect: 'Conexiones' },
  rows: {
    forge: { title: 'Taller de plugins', line: 'Empieza un plugin desde una plantilla y pruébalo sobre la marcha' },
    packages: { title: 'Empaquetado de plugins', line: 'Crea un paquete instalable y revísalo antes de compartirlo' },
    feedback: { title: 'Mis comentarios e incidencias', line: 'Los comentarios y respuestas que recibiste en el mercado' },
    runs: { title: 'Ejecuciones', line: 'Qué pasó cada vez que se llamó a un plugin' },
    logs: { title: 'Registros del servidor', line: 'El registro del servicio de plugins, línea a línea' },
    overview: { title: 'Resumen', line: 'Cómo está el servicio de plugins y cuánto usa cada uno' },
    runtimeScheduler: { title: 'Entorno y pools', line: 'Pools compartidos, espera activa y diagnóstico' },
    models: { title: 'Ranuras de modelo', line: 'Las conexiones a modelos que pueden usar los plugins y los familiares' },
    mcp: { title: 'Servicios MCP', line: 'Conecta servicios de herramientas externos' },
    runtime: { title: 'Segundo entorno de ejecución', line: 'Un entorno de ejecución opcional y los plugins que trae' },
    adapter: { title: 'UI del adaptador', line: 'La página que trae consigo un plugin adaptador' },
  },
}

export default messages
