import type { DiskSpaceMessages } from './en-US'

const messages: DiskSpaceMessages = {
  disk: {
    lead: 'ディスク {disk} の空きは残り {free}',
    lowData: '{needed} を切ると、にゃんパワーは新しい用件を受け付けません',
    lowProject: '{needed} を切ると、このディスクのプロジェクトは新しい用件を受け付けません',
    blockedData: '新しい用件の受け付けを止めています。{needed} 以上空けば再開します',
    blockedProject: 'このディスクのプロジェクトは新しい用件の受け付けを止めています。{needed} 以上空けば再開します',
    clean: '片付ける',
  },
}

export default messages
