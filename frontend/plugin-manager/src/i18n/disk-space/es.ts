import type { DiskSpaceMessages } from './en-US'

const messages: DiskSpaceMessages = {
  disk: {
    lead: 'Quedan {free} en el disco {disk}',
    lowData: 'Con menos de {needed}, NekoPower no acepta tareas nuevas',
    lowProject: 'Con menos de {needed}, los proyectos de este disco no aceptan tareas nuevas',
    blockedData: 'NekoPower no acepta tareas nuevas hasta que haya {needed} libres',
    blockedProject: 'Los proyectos de este disco no aceptan tareas nuevas hasta que haya {needed} libres',
    clean: 'Limpiar',
  },
}

export default messages
