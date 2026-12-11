import type { PluginDetailMessages } from './en-US'

const messages: PluginDetailMessages = {
  nav: '이 페이지',
  notFoundBack: '플러그인으로 돌아가기',
  sections: { intro: '소개', settings: '설정', models: '모델', diagnose: '진단' },
  source: { title: '출처', installedOn: '{date} 설치' },
  update: { text: '새 버전 {version}이(가) 있습니다', go: '업데이트' },
  side: { label: '보기 전환', detail: '상세', unsaved: '저장하지 않은 변경이 있습니다' },
  panel: { enlarge: '크게 보기', off: '실행 중이 아닙니다. 켜면 패널을 볼 수 있습니다.', turnOn: '켜기' },
  menu: {
    label: '더 보기',
    profileNow: '「{name}」 사용 중',
    autoStart: 'N.E.K.O와 함께 시작',
    autoStartOn: '{name}은(는) 앞으로 N.E.K.O와 함께 시작됩니다',
    autoStartOff: '{name}은(는) 다음부터 자동으로 시작되지 않으며, 이번에는 그대로 사용할 수 있습니다',
    autoStartProject: '워크벤치 프로젝트는 지원하지 않습니다',
    autoStartHeld: '승인 대기 중',
    autoStartDisabled: '플러그인도 활성화됩니다',
    on: '켜짐',
    off: '꺼짐',
    uninstall: '제거',
    exported: '{name}을(를) 내보냈습니다',
  },
  settings: {
    changed: '{count}개 변경',
    notSaved: '저장 안 됨',
    undo: '되돌리기',
    save: '저장',
    saveReload: '저장 후 리로드',
    pendingApply: '저장했습니다. 리로드하면 적용됩니다',
    reloadNow: '지금 리로드',
    barLabel: '설정 변경 사항',
    editingProfile: '편집 중인 프로필은 「{name}」이고, 사용 중인 프로필은 「{active}」입니다.',
    profileInUse: '사용 중',
  },
  permissions: {
    lead: '변경 사항은 다음 호출부터 적용됩니다',
    reconcile: '선언 대조',
    reconcileHint: '플러그인이 선언한 권한과 코드 스캔에서 발견된 권한',
  },
  diagnose: {
    title: '플러그인 진단',
    lead: '플러그인이 반응하지 않거나 이상하게 동작할 때 확인하세요',
    where: '개발자 센터에서 열립니다',
    pick: '플러그인 선택',
    detail: '플러그인 상세',
    tabs: { logs: '로그', entries: '엔트리 포인트', metrics: '성능', manifest: '매니페스트', info: '기본 정보' },
  },
  overview: {
    more: '외 {count}개',
    showMore: '더 보기',
  },
}

export default messages
