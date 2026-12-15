// A plugin's own page, the plugin diagnosis page and the permission overview
// (components/plugin/detail/words.ts). Loaded with those pages, not with the first screen.
const messages = {
  nav: 'On this page',
  notFoundBack: 'Back to plugins',
  sections: { intro: 'About', settings: 'Settings', models: 'Models', diagnose: 'Diagnosis' },
  source: { title: 'Source', installedOn: 'Installed {date}' },
  update: { text: 'Version {version} is available', go: 'Update' },
  side: { label: 'What to look at', detail: 'Details', unsaved: 'There are changes not saved yet' },
  panel: { enlarge: 'Enlarge', off: 'It is not running. Turn it on to see its panel.', turnOn: 'Turn on' },
  use: {
    row: 'Use this plugin',
    busy: 'Switching',
    thenOn: 'Start once by default. You can also choose to start with N.E.K.O.',
    thenOff: 'Switched off, it stops and no longer starts with N.E.K.O.',
    thenOffIdle: 'Switched off, it no longer starts with N.E.K.O.',
    thenOnOnce: 'Switched on, it starts.',
    thenOffOnce: 'Switched off, it stops.',
  },
  menu: {
    label: 'More',
    profileNow: 'Using “{name}”',
    autoStart: 'Start with N.E.K.O',
    autoStartOn: '{name} will start with N.E.K.O from now on',
    autoStartOff: '{name} will not start by itself next time; it keeps running for now',
    autoStartProject: 'Not for workbench projects',
    autoStartHeld: 'Awaiting your approval',
    autoStartDisabled: 'Turns the plugin on too',
    on: 'On',
    off: 'Off',
    uninstall: 'Uninstall',
    exported: 'Exported {name}',
  },
  settings: {
    changed: '{count} change | {count} changes',
    notSaved: 'not saved yet',
    undo: 'Undo',
    save: 'Save',
    saveReload: 'Save and reload',
    pendingApply: 'Saved. Takes effect after a reload',
    reloadNow: 'Reload now',
    barLabel: 'Changes to the settings',
    editingProfile: 'You are editing the profile “{name}”; “{active}” is in use.',
    profileInUse: 'In use',
  },
  permissions: {
    lead: 'A change applies from the next call',
    reconcile: 'Declared and found',
    reconcileHint: 'What the plugin declares, next to what a scan of its code found',
  },
  diagnose: {
    title: 'Plugin diagnosis',
    lead: 'Look here when the plugin does not respond or misbehaves',
    where: 'These open in the developer center',
    pick: 'Choose a plugin',
    detail: 'Plugin details',
    tabs: { logs: 'Log', entries: 'Entry points', metrics: 'Performance', manifest: 'Manifest', info: 'Basics' },
  },
  overview: {
    more: 'and {count} more',
    showMore: 'Show more',
  },
}

type Widen<T> = { [K in keyof T]: T[K] extends string ? string : Widen<T[K]> }
export type PluginDetailMessages = Widen<typeof messages>

export default messages
