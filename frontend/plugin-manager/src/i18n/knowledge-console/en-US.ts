/**
 * Words of the knowledge base's pages that are new with their redesign (the rest are `knowledge.*` in
 * the main packs). Not in the main packs: they come with those pages, all eight languages together
 * (components/knowledge/words.ts). One module per language, all of one shape.
 */
const messages = {
  status: 'What she can look up while chatting: {count} entry in use | What she can look up while chatting: {count} entries in use',
  head: {
    market: 'Find in the market',
    marketHint: 'Opens the market’s knowledge page in a browser',
    more: 'More',
    diagnostics: 'Diagnostics',
    later: 'Temporary',
  },
  overview: {
    master: 'Look things up while chatting',
    masterHint: 'Before she answers you, she goes through the packs that are on',
    masterOffHint: 'She looks nothing up and indexing is paused; everything imported is kept',
    entries: 'entry | entries',
    packs: 'data pack | data packs',
    off: 'switched off',
    entriesOff: '{count} of them off',
    index: 'Vectors {ready} / {total}, {percent}%',
    manage: 'Manage packs',
    all: 'All {count} packs',
  },
  entries: {
    search: 'Find an entry, e.g. “washing machine”',
    count: '{count} entry | {count} entries',
    range: 'Entries {from} to {to}',
    page: 'Page {page}',
    pager: 'Pages of entries',
    on: 'In use',
    off: 'Off',
    empty: 'No entries yet',
    emptyHint: 'Import a data pack and its entries show up here',
    noMatch: 'No entry fits',
    clear: 'Show all',
    from: 'From “{name}”',
    use: 'Use this entry in chat',
    useHint: 'Turned off, she no longer finds it',
  },
  packs: {
    count: '{total} data packs, {on} on',
    formats: 'JSON, ZIP, TXT, Markdown, DOCX and PDF can be imported',
    rowCount: '{count} entry | {count} entries',
    own: 'Imported by you',
    market: 'From the market',
    openLabel: '{name}, details',
    switchLabel: 'Use {name}',
    empty: 'No data packs yet',
    emptyHint: 'Import your own files, or find some in the market',
    jobs: 'In progress',
    unfinished: 'Not finished',
    jobImport: 'Import',
    jobExport: 'Export',
    cancelExport: 'Cancel export',
    cancelExportConfirm: 'Cancel exporting {name}?',
    broken: 'Worth a look: {packs}',
  },
  pack: {
    settings: 'Settings',
    exports: 'Export',
    notUsed: 'Not used',
    useHint: 'She goes through its entries while chatting',
    materialHint: 'Knowledge is looked up; a corpus is samples of how to talk',
    id: 'ID',
    origin: 'Origin',
    version: 'Version',
    removePack: 'Remove this pack',
    removeHint: 'Its entries leave the knowledge base',
    docMeta: '{chars} characters, version {version}',
    docMetaRemoved: '{chars} characters',
    versionName: 'Version {version}',
    current: 'Current',
  },
  diagnostics: {
    title: 'Knowledge diagnostics',
    back: 'Knowledge base',
  },
}

export type KnowledgeConsoleMessages = typeof messages
export default messages
