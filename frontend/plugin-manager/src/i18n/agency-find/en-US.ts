/** Looking for what was said, keeping one at the top, being told that something is over: the words of `agency/sessions/`. */
const messages = {
  find: {
    close: 'Stop looking',
    said: 'In what was said',
    older: 'Look further back',
    reading: 'Still reading through what was said earlier',
    morePlaces: '1 more place | {count} more places',
    from: { user: 'You: ', character: 'Passed on: ', familiar: 'Another familiar: ', schedule: 'On schedule: ', host: 'NekoPower: ' },
  },
  pin: { group: 'Pinned', on: 'Pin to the top', off: 'Unpin' },
  notice: {
    entry: 'Tell me when any of them is done',
    isOn: 'On',
    isOff: 'Off',
    ask: 'Want a notification when it is done?',
    yes: 'Yes, tell me',
    no: 'No, thanks',
    blocked: 'The system does not allow it',
    over: { done: '{name} is done', failed: '{name} did not get it done', stuck: '{name} is stuck', changes: '{name} has changes for you to look at' },
  },
}

export default messages
export type FindMessages = typeof messages
