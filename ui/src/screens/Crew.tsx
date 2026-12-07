import { Navigate } from 'react-router-dom'
import { Avatar, Icon, RoleTag, specFor } from '../lib/avatar'
import { useProject } from '../Shell'
import { Empty, ErrorBox, Loading, PageHead } from '../ui'
import { CrewCard, crewSorted } from './CrewCard'

export default function Crew() {
  const { pid, detail, detailError } = useProject()
  if (!pid) return <Navigate to="/" replace />
  if (detailError) return <ErrorBox error={detailError} what="Could not load the crew." />
  if (!detail) return <Loading />
  return (
    <>
      <PageHead title="Crew" sub="The band">
        <button className="btn btn-line" disabled title="Agents are files in .moshpit/agents/ for now"><Icon name="userplus" />Create agent</button>
      </PageHead>
      <div className="note" style={{ marginBottom: 14 }}>Agents are defined in <code>.moshpit/agents/</code> and roles in <code>.moshpit/roles/</code> in the project repo. A create-agent form comes later. Every agent shows its job label (BACKEND, QA...) next to its stage name.</div>
      {detail.agents.length === 0
        ? <Empty icon="users" title="No agents yet">Agents show up here with a stage name, job label and live state. Sync the project and the default crew appears.</Empty>
        : <div className="crewgrid">{crewSorted(detail).map((a) => <CrewCard key={a.id} a={a} d={detail} />)}</div>}
      <h2 className="sec">Roles <small>the jobs</small></h2>
      <div className="grid cards">
        {detail.roles.map((r) => (
          <div key={r.id} className="card m">
            <Avatar spec={specFor(r)} size={48} />
            <div style={{ minWidth: 0 }}>
              <div className="nm">{r.name}</div>
              <div className="sub"><RoleTag role={r} />{r.band_name && <span title="Band name">{r.band_name}</span>}<span>{r.worker} / {r.model}</span><span>{r.mode} mode</span></div>
              <div className="ln">{r.purpose}</div>
            </div>
          </div>
        ))}
      </div>
    </>
  )
}
