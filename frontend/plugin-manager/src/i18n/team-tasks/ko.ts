import type { TeamTaskMessages } from './en-US'

const messages: TeamTaskMessages = {
  title: '작업 목록',
  whose: '{name}의 팀',
  now: '지금의 목록',
  updated: '{time} 갱신',
  replaying: '다시 보기는 {time} 시점이에요: 아래는 지금의 목록이고, 그 시점의 목록이 아니에요',
  close: '접기',
  empty: '아직 비어 있어요: 대장도 팀원도 아직 아무것도 적지 않았어요',
  unreadable: '지금은 이 목록을 읽을 수 없어요',
  more: '{count}개가 더 있어요',
  summary: '모두 {count}개 · 진행 중 {doing}개 · 완료 {done}개',
  summaryStuck: '모두 {count}개 · 진행 중 {doing}개 · 완료 {done}개 · 중간에 멈춤 {stuck}개',
  nobody: '아직 맡은 사역마가 없어요',
  waitsFor: '{ids} 완료를 기다리는 중',
  ready: '시작할 수 있어요',
  brief: '지시',
  briefCut: '지시가 길어서 앞부분만 보여요',
  statuses: { pending: '시작 전', in_progress: '진행 중', completed: '완료' },
  states: { landed: '병합됨', blocked: '막힘', failed: '실패', stopped: '중단됨' },
  briefsNow: '지시는 지금의 목록에서 가져왔어요',
  briefsGone: '이번 회차는 끝났고 목록에는 지금 다른 일이 있어서, 지시는 보이지 않아요',
  noTask: '목록에 이 사역마의 항목이 없어요',
  writes: '파일 변경',
  only: '이 팀만 보기',
}

export default messages
