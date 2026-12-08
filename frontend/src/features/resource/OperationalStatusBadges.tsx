import { operationalStatusLabels } from './personStatus'

export default function OperationalStatusBadges({ statuses }: { statuses: readonly string[] | undefined }) {
  return <div className="rm-status-list" aria-label="현재 상태">
    {operationalStatusLabels(statuses).map(label => <span key={label}
      title={label === '편성 대상' ? '개인 편성 자격 충족; 호환 분대의 빈자리를 보장하지 않습니다.'
        : label === '동원미지정' ? '동원 분류 정보; 훈련 계산에 사용하며 편성 자격을 제한하지 않습니다.'
        : label === '동원 상태 확인 필요' ? '저장된 동원 상태와 현재 연차 기록이 다릅니다. 상태를 확인하기 전까지 편성에서 제외됩니다.'
        : label === '고발 검토 대상' ? '검토용 경고; 편성 자격·우선순위에는 영향을 주지 않습니다.' : undefined}
      className={`rm-status ${label === '동원미지정' ? 'info' : label === '고발 검토 대상' || label.includes('확인 필요') ? 'warning' : label === '편성 대상' ? 'active' : 'other'}`}>{label}</span>)}
  </div>
}
