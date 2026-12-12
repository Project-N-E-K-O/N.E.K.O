import type { DevCenterMessages } from './en-US'

const messages: DevCenterMessages = {
  groups: { build: '開發', run: '執行', connect: '接入' },
  rows: {
    forge: { title: '外掛工坊', line: '從範本起一個外掛，邊改邊試' },
    packages: { title: '打包', line: '打成安裝包，檢查一遍再發' },
    feedback: { title: '我的意見回饋', line: '在市集裡收到的回饋和回覆' },
    runs: { title: '執行記錄', line: '外掛每次被呼叫的經過' },
    logs: { title: '伺服器日誌', line: '外掛服務一行一行的日誌' },
    overview: { title: '概況', line: '外掛服務的狀態，各外掛占了多少' },
    runtimeScheduler: { title: '執行與租戶', line: '共享池拓撲、按需待命與開發者診斷建議' },
    models: { title: '模型槽位', line: '外掛和使魔能用的模型連線' },
    mcp: { title: 'MCP 服務', line: '接上外部的工具服務' },
    runtime: { title: '第二執行環境', line: '可選的另一套執行環境，和它帶的外掛' },
    adapter: { title: '適配器介面', line: '適配器外掛自帶的介面' },
  },
}

export default messages
