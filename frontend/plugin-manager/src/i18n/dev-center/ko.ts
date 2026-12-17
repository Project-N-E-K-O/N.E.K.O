import type { DevCenterMessages } from './en-US'

const messages: DevCenterMessages = {
  groups: { build: '개발', run: '실행', connect: '연결' },
  rows: {
    forge: { title: '플러그인 공방', line: '템플릿으로 시작해 고치면서 바로 시험해요' },
    packages: { title: '플러그인 패키징', line: '설치 패키지로 묶고, 배포 전에 한 번 확인해요' },
    feedback: { title: '내 피드백', line: '마켓에서 받은 피드백과 답글' },
    runs: { title: '실행 기록', line: '플러그인이 호출될 때마다의 경과' },
    logs: { title: '서버 로그', line: '플러그인 서비스의 로그를 한 줄씩' },
    overview: { title: '개요', line: '플러그인 서비스 상태와 플러그인별 사용량' },
    runtimeScheduler: { title: '런타임 및 테넌트', line: '공유 풀, 온디맨드 대기 및 개발자 진단' },
    models: { title: '모델 슬롯', line: '플러그인과 사역마가 쓸 수 있는 모델 연결' },
    mcp: { title: 'MCP 서비스', line: '외부 도구 서비스를 연결해요' },
    runtime: { title: '두 번째 런타임', line: '선택해서 쓰는 또 하나의 런타임과 거기 딸린 플러그인' },
    adapter: { title: '어댑터 UI', line: '어댑터 플러그인에 딸린 화면' },
  },
}

export default messages
