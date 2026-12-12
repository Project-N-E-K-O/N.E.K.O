import type { DiskSpaceMessages } from './en-US'

const messages: DiskSpaceMessages = {
  disk: {
    lead: 'На диске {disk} осталось {free}',
    lowData: 'Если останется меньше {needed}, NekoPower перестанет брать новые задачи',
    lowProject: 'Если останется меньше {needed}, проекты на этом диске перестанут брать новые задачи',
    blockedData: 'NekoPower не берёт новые задачи, пока не будет свободно {needed}',
    blockedProject: 'Проекты на этом диске не берут новые задачи, пока не будет свободно {needed}',
    clean: 'Очистить',
  },
}

export default messages
