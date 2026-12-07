import { Link, Navigate, useNavigate } from 'react-router-dom'
import { api, isMissing, type Next } from '../api'
import { useAsync } from '../hooks'
import { Icon } from '../lib/avatar'
import { useProject } from '../Shell'
import { PHASE_FUN, useStore } from '../store'
import { Bar, Empty, ErrorBox, Guard, Loading, PageHead, PhaseBar, screenPath } from '../ui'
import { CrewCard, CrewLink, crewSorted } from './CrewCard'
import { PassCard } from './Pass'

const ICON: Record<string, string> = { sign: 'pen', answer: 'mic', approve: 'ticket', start: 'msg', start_design: 'image', review_design: 'image', plan: 'map', dispatch: 'send', wait: 'hourglass', idle: 'disc' }

export default function ProjectHome() {
  const { pid, detail, detailError, tick } = useProject()
  const nav = useNavigate()
  const { overview } = useStore()
  const nextQ = useAsync(() => api.next(pid!), [pid], tick)
  const appr = useAsync(() => api.approvals(pid!, 'open'), [pid], tick)
  if (!pid) return <Navigate to="/" replace />

  // /next may not exist yet: use the overview card as a fallback.
  const ov = overview?.projects.find((p) => p.id === pid)
  const next: Next | null = nextQ.data ?? (nextQ.error && isMissing(nextQ.error) && ov
    ? { phase: ov.phase, phases: ov.phases, progress: ov.progress, action: ov.next } : null)

  if (detailError) return <ErrorBox error={detailError} what="Could not load the project." />
  if (!detail) return <Loading />
  const passes = (appr.data?.items ?? []).filter((a) => a.mode === 'human')
  const phases = next?.phases?.length ? next.phases : detail.phases.map((p) => ({ id: p.id, name: p.name, fun: PHASE_FUN[p.id], status: p.id === detail.current_phase ? 'active' : 'todo' }))
  const act = next?.action
  const quiet = act?.kind === 'wait' || act?.kind === 'idle'

  return (
    <>
      <PageHead title={detail.name} sub={detail.repo_path}><Link to={`/p/${pid}/runs`} className="btn btn-line btn-sm"><Icon name="activity" />Runs</Link></PageHead>
      <PhaseBar phases={phases} />
      {next?.progress && next.progress.total > 0 && (
        <div style={{ margin: '12px 0 18px' }}>
          <div className="row" style={{ marginBottom: 4 }}><span className="plain">{next.progress.label ?? 'Progress'}</span><span className="grow" /><span className="plain" style={{ color: 'var(--text)' }}>{next.progress.done} of {next.progress.total}</span></div>
          <Bar value={next.progress.done} total={next.progress.total} />
        </div>
      )}
      <div style={{ height: 14 }} />

      {nextQ.loading && !next && <Loading />}
      {nextQ.error && !next && !isMissing(nextQ.error) && <ErrorBox error={nextQ.error} what="Could not load your move." />}
      {act && (
        <section className={`card hi move ${quiet ? 'quiet' : ''}`} aria-label="Your move">
          <div className="bulb"><Icon name={ICON[act.kind] || 'zap'} /></div>
          <div>
            <div className="eyebrow"><Icon name="zap" />{next?.waiting_on === 'agents' ? 'The band is playing' : 'Your move'}</div>
            <h2>{act.title}</h2>
            {act.detail && <p>{act.detail}</p>}
          </div>
          <button className="btn btn-go btn-big" onClick={() => nav(screenPath(pid, act.screen))}>{act.primary}<Icon name="chevron" /></button>
        </section>
      )}
      {!act && !nextQ.loading && (
        <Empty icon="disc" title="No next step yet" action={<Link to={`/p/${pid}/discovery`} className="btn btn-go">Open Discovery</Link>}>
          The next step for this project shows here as one big button once the backend can tell it. Start with Discovery.
        </Empty>
      )}

      <h2 className="sec">The crew <small>{detail.agents.length} agents</small><span className="grow" style={{ flex: 1 }} /><CrewLink pid={pid} /></h2>
      <div className="crewgrid">{crewSorted(detail).map((a) => <CrewCard key={a.id} a={a} d={detail} />)}</div>
      {detail.agents.length === 0 && <Empty icon="users" title="No crew yet">Agents appear here with a stage name and their job label. Sync the project to load the default crew.</Empty>}

      <h2 className="sec">Backstage passes waiting <small>{passes.length}</small></h2>
      <Guard loading={appr.loading} error={appr.error} what="passes">
        {passes.length === 0
          ? <div className="note">No passes waiting for you. When an agent needs a decision it shows up here and in Approvals.</div>
          : <div className="stack">{passes.slice(0, 4).map((a) => <PassCard key={a.id} a={a} d={detail} pid={pid} onDone={appr.reload} />)}
              {passes.length > 4 && <Link to={`/p/${pid}/approvals`} className="btn btn-line">All {passes.length} passes</Link>}</div>}
      </Guard>
    </>
  )
}
