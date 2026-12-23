import type { DiskSpaceMessages } from './en-US'

const messages: DiskSpaceMessages = {
  disk: {
    lead: '磁碟 {disk} 只剩 {free}',
    lowData: '少於 {needed} 時，喵能力就不接新任務了',
    lowProject: '少於 {needed} 時，這個磁碟上的專案就不接新任務了',
    blockedData: '喵能力先不接新任務，騰到 {needed} 以上就恢復',
    blockedProject: '這個磁碟上的專案先不接新任務，騰到 {needed} 以上就恢復',
    clean: '去清理',
  },
}

export default messages
