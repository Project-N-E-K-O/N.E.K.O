import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: 'Lista de tareas',
  whose: 'El equipo de {name}',
  now: 'Tal como está ahora',
  updated: 'actualizada a las {time}',
  replaying: 'La reproducción está en {time}: esta es la lista tal como está ahora, no como estaba entonces',
  close: 'Ocultar',
  empty: 'Todavía está vacía: ni el jefe ni su equipo han escrito en ella',
  unreadable: 'Ahora mismo no se puede leer la lista',
  more: '{count} más sin mostrar',
  summary: '{count} en total · {doing} en curso · {done} hechas',
  summaryStuck: '{count} en total · {doing} en curso · {done} hechas · {stuck} se quedaron a medias',
  nobody: 'Nadie la ha tomado todavía',
  waitsFor: 'Espera a {ids}',
  ready: 'Lista para empezar',
  brief: 'Encargo',
  briefCut: 'El encargo es largo: solo se muestra el principio',
  statuses: { pending: 'Sin empezar', in_progress: 'En curso', completed: 'Hecha' },
  states: { landed: 'Integrada', blocked: 'Atascada', failed: 'Fallida', stopped: 'Detenida' },
  briefsNow: 'Encargos tal como los tiene la lista ahora',
  briefsGone: 'Esa ronda terminó y la lista tiene ahora otro trabajo, así que no se muestran los encargos',
  noTask: 'No hay nada suyo en la lista',
  writes: 'cambia archivos',
  only: 'Solo este equipo',
}

export default messages
