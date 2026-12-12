import type { DevCenterMessages } from './en-US'

const messages: DevCenterMessages = {
  groups: { build: '开发', run: '运行', connect: '接入' },
  rows: {
    forge: { title: '插件工坊', line: '从模板起一个插件，边改边试' },
    packages: { title: '打包', line: '打成安装包，检查一遍再发' },
    feedback: { title: '我的反馈', line: '在市场里收到的反馈和回复' },
    runs: { title: '运行记录', line: '插件每次被调用的经过' },
    logs: { title: '服务器日志', line: '插件服务一行一行的日志' },
    overview: { title: '概况', line: '插件服务的状态，各插件占了多少' },
    runtimeScheduler: { title: '运行与租户', line: '共享池拓扑、按需待命与开发者诊断建议' },
    models: { title: '模型槽位', line: '插件和使魔能用的模型连接' },
    mcp: { title: 'MCP 服务', line: '接上外部的工具服务' },
    runtime: { title: '第二运行时', line: '可选的另一套运行时，和它带的插件' },
    adapter: { title: '适配器界面', line: '适配器插件自带的界面' },
  },
}

export default messages
