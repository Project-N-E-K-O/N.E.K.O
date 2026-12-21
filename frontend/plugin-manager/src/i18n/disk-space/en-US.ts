/** The words of the notice that a disk is low (DiskSpaceNotice). They come with it, not with the main packs. */
const messages = {
  disk: {
    lead: 'Only {free} left on the disk {disk}',
    lowData: 'Below {needed}, NekoPower takes no new tasks',
    lowProject: 'Below {needed}, the projects on this disk take no new tasks',
    blockedData: 'NekoPower takes no new tasks until {needed} is free again',
    blockedProject: 'The projects on this disk take no new tasks until {needed} is free again',
    clean: 'Clean up',
  },
}

export type DiskSpaceMessages = typeof messages
export default messages
