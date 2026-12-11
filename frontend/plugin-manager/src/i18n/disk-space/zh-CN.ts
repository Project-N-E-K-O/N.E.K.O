import type { DiskSpaceMessages } from './en-US'

const messages: DiskSpaceMessages = {
  disk: {
    lead: '磁盘 {disk} 只剩 {free}',
    lowData: '少于 {needed} 时，喵能力就不接新任务了',
    lowProject: '少于 {needed} 时，这个盘上的项目就不接新任务了',
    blockedData: '喵能力先不接新任务，腾到 {needed} 以上就恢复',
    blockedProject: '这个盘上的项目先不接新任务，腾到 {needed} 以上就恢复',
    clean: '去清理',
  },
}

export default messages
