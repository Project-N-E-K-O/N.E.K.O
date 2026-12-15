/**
 * Words of the plugins' Installed and Market tabs (views/PluginList.vue, components/plugin/MarketPanel.vue
 * and what they open). Not in the main packs: they come with those pages, all eight languages together
 * (components/plugin/console/words.ts). One module per language, all of one shape.
 */
const messages = {
  installed: {
    search: 'Search plugins',
    filterLabel: 'Show',
    filter: { all: 'All', running: 'Running', stopped: 'Off', error: 'Stopped by an error', update: 'Has an update' },
    more: 'More',
    menu: {
      checkUpdates: 'Check for updates',
      checking: 'Checking…',
      import: 'Import',
      importing: 'Importing…',
      refresh: 'Refresh',
      reloadAll: 'Reload all',
      packages: 'Packaging',
      later: 'Temporary',
    },
    attention: {
      lead: 'Worth a look',
      updates: '{count} plugin has an update | {count} plugins have updates',
      updatesGo: 'Update',
      errors: '{count} plugin stopped by an error | {count} plugins stopped by an error',
      errorsGo: 'Show',
      undecided: '{count} plugin is waiting for your decision on permissions | {count} plugins are waiting for your decision on permissions',
      undecidedGo: 'Decide',
    },
    state: { running: 'Running', standby: 'Standby', off: 'Off', stopped: 'Stopped', starting: 'Starting', waiting: 'Waiting', deps: 'Needs its dependencies' },
    diagnose: 'Diagnose',
    adapter: 'Adapter',
    openLabel: '{name}, details',
    switchLabel: 'Use {name}',
    confirmStart: 'Start {name}',
    rememberStart: 'Also start with N.E.K.O (optional)',
    startNow: 'Start',
    cardMore: 'More for {name}',
    switchedOn: '{name} is on, and starts with N.E.K.O from now on',
    switchedOff: '{name} is off, and no longer starts by itself',
    switchedOnOnce: '{name} is running',
    switchOnFailed: 'Could not turn on {name}; nothing was changed',
    switchOffFailed: 'Could not turn off {name}; nothing was changed',
    switchUndoFailed: '{name} is running, but whether it starts with N.E.K.O could not be set; check it on its page',
    switchUndoOffFailed: '{name} stopped, but whether it starts with N.E.K.O could not be changed; check it on its page',
    empty: 'No plugins yet',
    emptyGo: 'Browse the market',
    noMatch: 'No plugin fits',
    clear: 'Show all',
  },
  updates: {
    title: 'Updates',
    sub: '{count} plugin can be updated | {count} plugins can be updated',
    subNone: 'Nothing to update',
    recheck: 'Check again',
    close: 'Close',
  },
  market: {
    search: 'Search the market',
    count: '{count} plugin | {count} plugins',
    categories: 'Categories',
    sort: 'Sort',
    downloads: '{count} download | {count} downloads',
    channel: 'Channel',
    openInBrowser: 'Open in browser',
    account: {
      login: 'Sign in',
      connected: 'Signed in',
      pending: 'Confirming…',
      logout: 'Sign out',
    },
    action: {
      install: 'Install',
      installed: 'Installed',
      upgrade: 'Update to {version}',
      builtin: 'Built-in version in use',
      blocked: 'Update by hand',
      unavailable: 'No version yet',
    },
    progress: {
      label: 'Install progress of {name}',
      view: 'Details',
      cancel: 'Cancel',
    },
    drawer: {
      sections: { readme: 'About', versions: 'Versions', comments: 'Comments', issues: 'Feedback' },
      by: 'by {author}',
      source: 'Source',
      close: 'Close',
    },
    empty: {
      notConfigured: 'The plugin market is not set up',
      notConfiguredHint: 'Set NEKO_MARKET_API_URL to the market’s address, then open this tab again',
      loadFailed: 'The market could not be reached',
      retry: 'Try again',
      noResults: 'Nothing found',
    },
    pager: { label: 'Pages', prev: 'Previous', next: 'Next' },
  },
}

export type PluginConsoleMessages = typeof messages
export default messages
