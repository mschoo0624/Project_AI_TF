import { useEffect, useMemo, useState } from 'react'
import {
  ApiError, errorText, fetchRankingRules, isAbort, resetRankingRules, saveRankingRules, tryRankingRules,
  type RankingRulesDiff, type RankingRulesView, type RuleGroupKey, type RuleItemKind, type RuleSubOrder,
} from './formationApi'
import {
  ETC_TIER, RULE_GROUP_KEYS, TIER_NAMES, addItem, draftFromTabs, itemKey, moveItem, removeItem,
  rulesLabel, sameDraft, searchCatalog, setSubOrder, tierOf, toPayload, type DraftItem, type RulesDraft,
} from './rankingRules'

type CatalogEntry = { kind: RuleItemKind; value: string; text: string; label: string }
type KindFilter = 'all' | RuleItemKind

const GROUP_TITLES: Record<RuleGroupKey, string> = { 병사: '병', 부사관: '부사관', 장교: '장교' }

type SpecialtyInfo = ReadonlyMap<string, { name: string; position: string }>

function itemLabel(item: { kind: RuleItemKind; value: string }, tab: RuleGroupKey, info: SpecialtyInfo): string {
  if (item.kind === 'position') return item.value === '보병' && tab === '병사' ? '보병 (병장만)' : item.value
  const entry = info.get(item.value)
  return entry ? `${item.value} ${entry.name}` : item.value
}

function failureText(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError && (cause.status === 401 || cause.status === 403)) {
    return '순위 기준을 변경할 권한이 없습니다. 로그인한 담당자만 변경할 수 있습니다.'
  }
  return errorText(cause, fallback)
}

/**
 * 순위 기준 editor for one 동대: tabs 병/부사관/장교, tiers 1·2·3순위 + 기타, and the complete
 * 직책·주특기 catalog from the backend. "적용해 보기" asks the backend who would move (nothing
 * saved); 저장 and 기본값으로 되돌리기 are versioned and audited by the backend.
 */
export default function RankingRulesPanel({ nodeId, onSaved, onClose }: {
  nodeId: number
  onSaved: (result: RankingRulesDiff, action: 'save' | 'reset') => void
  onClose: () => void
}) {
  const [reload, setReload] = useState(0)
  const [loaded, setLoaded] = useState<{ key: number; view: RankingRulesView | null; error: string } | null>(null)
  const [draft, setDraft] = useState<RulesDraft | null>(null)
  const [group, setGroup] = useState<RuleGroupKey>('병사')
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState<KindFilter>('all')
  const [trial, setTrial] = useState<{ draft: RulesDraft; result: RankingRulesDiff } | null>(null)
  const [busy, setBusy] = useState<'' | 'try' | 'save' | 'reset'>('')
  const [actionError, setActionError] = useState('')
  const [stale, setStale] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    fetchRankingRules(nodeId, controller.signal).then(view => {
      if (controller.signal.aborted) return
      setLoaded({ key: reload, view, error: '' })
      setDraft(draftFromTabs(view.groups))
      setTrial(null)
      setStale('')
      setActionError('')
    }).catch(cause => {
      if (controller.signal.aborted || isAbort(cause)) return
      setLoaded({ key: reload, view: null, error: errorText(cause, '순위 기준을 불러오지 못했습니다.') })
    })
    return () => controller.abort()
  }, [nodeId, reload])

  const loading = loaded === null || loaded.key !== reload
  const view = loading ? null : loaded.view
  const base = useMemo(() => view ? draftFromTabs(view.groups) : null, [view])
  const dirty = !!(draft && base && !sameDraft(draft, base))
  const currentTrial = trial && draft && sameDraft(trial.draft, draft) ? trial.result : null

  const specialtyInfo = useMemo(() => new Map((view?.catalog.specialties ?? []).map(entry => [entry.value, entry])), [view])
  const labelOf = (item: { kind: RuleItemKind; value: string }, tab: RuleGroupKey) => itemLabel(item, tab, specialtyInfo)
  const catalogEntries = useMemo<CatalogEntry[]>(() => view ? [
    ...view.catalog.positions.map(entry => ({
      kind: 'position' as const, value: entry.value, text: `직책 ${entry.specialties.join(' ')}`,
      label: entry.value === '보병' && group === '병사' ? '보병 (병장만)' : entry.value,
    })),
    ...view.catalog.specialties.map(entry => ({
      kind: 'specialty' as const, value: entry.value, text: `주특기 ${entry.name} ${entry.position} ${entry.category ?? ''}`,
      label: `${entry.value} ${entry.name}`,
    })),
  ] : [], [view, group])
  const shownCatalog = useMemo(() => searchCatalog(
    kind === 'all' ? catalogEntries : catalogEntries.filter(entry => entry.kind === kind), query,
  ), [catalogEntries, kind, query])

  // Where unlisted items rank comes from the backend: the loaded tab, or the trial for this draft.
  // An edited, untried tab is customized, so its unlisted items fall into 기타.
  const restTier = (tab: RuleGroupKey) => {
    if (!view || !draft || !base) return 2
    if (currentTrial) return currentTrial.rules.groups[tab].rest_tier
    return sameDraft({ ...base, [tab]: draft[tab] }, base) ? view.groups[tab].rest_tier : ETC_TIER
  }
  const restText = (tab: RuleGroupKey) => restTier(tab) === ETC_TIER ? '미지정 항목' : '나머지 전체 (기본)'

  const conflicts = useMemo(() => {
    if (!draft) return []
    const lines: string[] = []
    for (const item of draft[group].flat()) {
      if (item.kind !== 'specialty') continue
      const position = specialtyInfo.get(item.value)?.position
      if (!position) continue
      const specialtyTier = tierOf(draft, group, 'specialty', item.value)
      const positionTier = tierOf(draft, group, 'position', position)
      if (positionTier >= 0 && positionTier !== specialtyTier) {
        lines.push(`주특기 ${itemLabel(item, group, specialtyInfo)}(${TIER_NAMES[specialtyTier]})와 직책 ${position}(${TIER_NAMES[positionTier]})이 다른 구간에 있습니다. 주특기 항목이 우선합니다.`)
      }
    }
    return lines
  }, [draft, group, specialtyInfo])

  const edit = (next: RulesDraft) => { setDraft(next); setActionError('') }
  const runTry = async () => {
    if (!draft || busy) return
    setBusy('try'); setActionError('')
    try {
      const result = await tryRankingRules(nodeId, toPayload(draft))
      setTrial({ draft, result })
    } catch (cause) { setActionError(failureText(cause, '순위 기준을 적용해 보지 못했습니다.')) }
    finally { setBusy('') }
  }
  const handleWriteError = (cause: unknown, fallback: string) => {
    if (cause instanceof ApiError && cause.status === 409) setStale(errorText(cause, '다른 사용자가 순위 기준을 먼저 변경했습니다.'))
    else setActionError(failureText(cause, fallback))
  }
  const save = async () => {
    if (!draft || !view || busy) return
    setBusy('save'); setActionError(''); setStale('')
    try { onSaved(await saveRankingRules(nodeId, toPayload(draft), view.version), 'save') }
    catch (cause) { handleWriteError(cause, '순위 기준을 저장하지 못했습니다.') }
    finally { setBusy('') }
  }
  const reset = async () => {
    if (!view || busy) return
    if (!window.confirm(`${view.root_name}의 순위 기준을 기본값으로 되돌리시겠습니까?\n병·부사관·장교 모든 탭이 기본 순위(보병 → 운전병 → 나머지)로 돌아갑니다.`)) return
    setBusy('reset'); setActionError(''); setStale('')
    try { onSaved(await resetRankingRules(nodeId, view.version), 'reset') }
    catch (cause) { handleWriteError(cause, '순위 기준을 기본값으로 되돌리지 못했습니다.') }
    finally { setBusy('') }
  }
  const close = () => {
    if (busy) return
    if (dirty && !window.confirm('저장하지 않은 순위 기준 변경이 있습니다. 닫으시겠습니까?')) return
    onClose()
  }

  const tabItems = draft?.[group] ?? [[], [], [], []]
  const subOrderOptions = Object.entries(view?.sub_orders ?? {}) as [RuleSubOrder, string][]
  const itemRow = (item: DraftItem, tier: number, index: number, count: number) => {
    const name = labelOf(item, group)
    return <li key={itemKey(item)} className="rr-item">
      <div className="rr-item-head">
        <span className="rr-item-kind">{item.kind === 'position' ? '직책' : '주특기'}</span>
        <strong>{name}</strong>
      </div>
      <div className="rr-item-tools">
        <select aria-label={`${name} 세부 순서`} value={item.sub_order}
          onChange={event => edit(setSubOrder(draft!, group, item.kind, item.value, event.target.value as RuleSubOrder))}>
          {subOrderOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <button type="button" aria-label={`${name} 위로`} disabled={index === 0}
          onClick={() => edit(moveItem(draft!, group, item.kind, item.value, -1))}>↑</button>
        <button type="button" aria-label={`${name} 아래로`} disabled={index === count - 1}
          onClick={() => edit(moveItem(draft!, group, item.kind, item.value, 1))}>↓</button>
        <select aria-label={`${name} 구간 이동`} value={tier}
          onChange={event => edit(addItem(draft!, group, Number(event.target.value), item.kind, item.value))}>
          {TIER_NAMES.map((label, value) => <option key={label} value={value}>{label}</option>)}
        </select>
        <button type="button" aria-label={`${name} 빼기`}
          onClick={() => edit(removeItem(draft!, group, item.kind, item.value))}>✕</button>
      </div>
    </li>
  }

  return <div className="rr-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) close() }}>
    <section className="rr-dialog" role="dialog" aria-modal="true" aria-labelledby="rr-title"
      aria-busy={loading || !!busy} onKeyDown={event => { if (event.key === 'Escape') close() }}>
      <header className="rr-header">
        <div>
          <h2 id="rr-title">순위 기준 {view && <small>{view.root_name} · {rulesLabel(view)}</small>}</h2>
          <p>직책·주특기를 1·2·3순위와 기타에 배치합니다. 한 항목은 한 구간에만 둘 수 있고, 주특기 항목이 직책 항목보다 우선합니다.
            편성 자격과 분대 호환은 바뀌지 않으며, 미리보기·배치 가능 인원·추천·전입 제안·훈련 배정 목록이 같은 기준을 씁니다.</p>
        </div>
        <button type="button" className="rr-close" aria-label="닫기" disabled={!!busy} onClick={close}>✕</button>
      </header>

      {loading && <p className="rr-status" role="status">순위 기준을 불러오는 중…</p>}
      {!loading && loaded?.error && <div className="rr-error" role="alert">
        <p>{loaded.error}</p><button type="button" onClick={() => setReload(count => count + 1)}>다시 시도</button>
      </div>}

      {view && draft && <>
        <div className="rr-tabs" role="tablist" aria-label="인원 구분">
          {RULE_GROUP_KEYS.map(key => <button key={key} type="button" role="tab" aria-selected={group === key}
            className={group === key ? 'is-active' : ''} onClick={() => setGroup(key)}>
            {GROUP_TITLES[key]} <small>{draft[key].flat().length}</small>
          </button>)}
        </div>

        <div className="rr-body">
          <section className="rr-catalog" aria-label="직책·주특기 목록">
            <div className="rr-catalog-tools">
              <input type="search" value={query} placeholder="직책·주특기 검색 (예: 운전, 411101)"
                aria-label="직책·주특기 검색" onChange={event => setQuery(event.target.value)} />
              <select value={kind} aria-label="항목 종류" onChange={event => setKind(event.target.value as KindFilter)}>
                <option value="all">전체</option><option value="position">직책</option><option value="specialty">주특기</option>
              </select>
            </div>
            <p className="rr-catalog-count">{shownCatalog.length}개 · 버튼을 눌러 {GROUP_TITLES[group]} 구간에 추가</p>
            {shownCatalog.length === 0
              ? <p className="rr-empty">검색 조건에 맞는 직책·주특기가 없습니다.</p>
              : <ul className="rr-catalog-list">{shownCatalog.map(entry => {
                const current = tierOf(draft, group, entry.kind, entry.value)
                return <li key={itemKey(entry)}>
                  <div><span className="rr-item-kind">{entry.kind === 'position' ? '직책' : '주특기'}</span>
                    <span>{entry.label}</span>
                    {entry.kind === 'specialty' && <small>{specialtyInfo.get(entry.value)?.position}</small>}
                  </div>
                  <div className="rr-catalog-add" role="group" aria-label={`${entry.label} 구간 선택`}>
                    {TIER_NAMES.map((label, tier) => <button key={label} type="button"
                      className={current === tier ? 'is-current' : ''} aria-pressed={current === tier}
                      onClick={() => edit(current === tier ? removeItem(draft, group, entry.kind, entry.value)
                        : addItem(draft, group, tier, entry.kind, entry.value))}>{label}</button>)}
                  </div>
                </li>
              })}</ul>}
          </section>

          <section className="rr-tiers" aria-label={`${GROUP_TITLES[group]} 순위 구간`}>
            {TIER_NAMES.map((label, tier) => <div key={label} className={`rr-tier ${tier === ETC_TIER ? 'is-etc' : ''}`}>
              <h3>{label} <small>{tabItems[tier].length}</small></h3>
              {tabItems[tier].length === 0 && restTier(group) !== tier && <p className="rr-empty">항목 없음</p>}
              <ol>{tabItems[tier].map((item, index) => itemRow(item, tier, index, tabItems[tier].length))}</ol>
              {restTier(group) === tier && <p className="rr-rest" title="목록에 없는 직책·주특기는 이 구간에서 정렬됩니다.">
                {restText(group)}</p>}
            </div>)}
          </section>
        </div>

        <div className="rr-notes">
          <p>소총수는 어느 분대에나 배치할 수 있으며, 같은 구간 안에서 마지막에 정렬됩니다.</p>
          {group === '병사' && <p>병 탭의 "보병 (병장만)"은 병장만 해당 구간으로 올립니다.</p>}
          {conflicts.map(line => <p key={line} className="rr-warning" role="status">⚠ {line}</p>)}
        </div>

        {currentTrial && <section className="rr-trial" aria-label="적용해 보기 결과">
          <h3>적용해 보기: <b>{currentTrial.changed_count}명의 순위가 바뀜</b>
            <small> (구간 변경 {currentTrial.tier_changed_count}명 · 편성 대상 {currentTrial.pool_count}명 · 저장 전)</small></h3>
          {currentTrial.changes.length === 0
            ? <p className="rr-empty">현재 편성 대상 중 순위가 바뀌는 인원이 없습니다.</p>
            : <div className="rr-trial-scroll"><table>
              <thead><tr><th scope="col">이름</th><th scope="col">군번</th><th scope="col">이전</th><th scope="col">변경 후</th><th scope="col">사유</th></tr></thead>
              <tbody>{currentTrial.changes.slice(0, 100).map(row => <tr key={row.military_number}>
                <td>{row.name} <small>{row.rank ?? ''}</small></td><td>{row.military_number}</td>
                <td>{row.before.label} {row.before.order}번째</td>
                <td><b>{row.after.label} {row.after.order}번째</b></td>
                <td>{row.after.reason}</td>
              </tr>)}</tbody>
            </table></div>}
        </section>}

        {stale && <div className="rr-error" role="alert">
          <p><strong>순위 기준이 이미 변경되었습니다.</strong> {stale}</p>
          <button type="button" onClick={() => setReload(count => count + 1)}>새로 불러오기</button>
        </div>}
        {actionError && <p className="rr-error" role="alert">{actionError}</p>}

        <footer className="rr-footer">
          <button type="button" className="rr-reset" disabled={!!busy} onClick={() => void reset()}>
            {busy === 'reset' ? '되돌리는 중…' : '기본값으로 되돌리기'}</button>
          <span className="rr-footer-spacer" />
          {dirty && <span className="rr-dirty">저장하지 않은 변경</span>}
          <button type="button" disabled={!!busy} onClick={close}>취소</button>
          <button type="button" disabled={!!busy} onClick={() => void runTry()}>
            {busy === 'try' ? '계산 중…' : '적용해 보기'}</button>
          <button type="button" className="rr-save" disabled={!!busy || !dirty || !!stale} onClick={() => void save()}>
            {busy === 'save' ? '저장 중…' : '저장'}</button>
        </footer>
      </>}
    </section>
  </div>
}
