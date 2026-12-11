import type { DiskSpaceMessages } from './en-US'

const messages: DiskSpaceMessages = {
  disk: {
    lead: '디스크 {disk}에 {free}만 남았어요',
    lowData: '{needed}보다 적어지면 냥파워가 새 일을 받지 않아요',
    lowProject: '{needed}보다 적어지면 이 디스크의 프로젝트가 새 일을 받지 않아요',
    blockedData: '냥파워가 새 일을 받지 않고 있어요. {needed} 이상 비우면 다시 시작해요',
    blockedProject: '이 디스크의 프로젝트가 새 일을 받지 않고 있어요. {needed} 이상 비우면 다시 시작해요',
    clean: '정리하기',
  },
}

export default messages
