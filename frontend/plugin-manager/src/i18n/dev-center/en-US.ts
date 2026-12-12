/**
 * Words of the developer center's landing page (views/DevCenter.vue). Not in the main packs:
 * they are wanted only once the developer center is opened, and come with it, all eight
 * languages together (devCenterWords.ts). One module per language, all of one shape.
 */
const messages = {
  groups: { build: 'Build', run: 'Run', connect: 'Connect' },
  rows: {
    forge: { title: 'Plugin forge', line: 'Start a plugin from a template and try it as you go' },
    packages: { title: 'Packaging', line: 'Pack plugins into an installer and check them before sharing' },
    feedback: { title: 'My feedback', line: 'Feedback and replies you got on the market' },
    runs: { title: 'Runs', line: 'What happened each time a plugin was called' },
    logs: { title: 'Server logs', line: 'The plugin service’s log, line by line' },
    overview: { title: 'Overview', line: 'How the plugin service is doing, and what the plugins take' },
    runtimeScheduler: { title: 'Runtime & tenants', line: 'Shared pools, standby plugins, and developer diagnostics' },
    models: { title: 'Model slots', line: 'The model connections plugins and familiars can use' },
    mcp: { title: 'MCP services', line: 'Connect outside tool services' },
    runtime: { title: 'Second runtime', line: 'An optional second runtime, and the plugins it brings' },
    adapter: { title: 'Adapter UI', line: 'The page an adapter plugin brings with it' },
  },
}

export type DevCenterMessages = typeof messages
export default messages
