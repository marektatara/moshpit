import { useState } from 'react'
import { api, type SourceDraft, type SourceInfo, type SourceKind } from '../api'
import { Icon } from '../lib/avatar'
import { ErrorBox, Modal, ago, useAction } from '../ui'

/** Where a source comes from. The connector kinds are read by the source fetcher (Crate Diggers) with read
 *  tools only; text and uploads need no fetch. */
export const KINDS: { id: SourceKind; name: string; hint: string }[] = [
  { id: 'discord', name: 'Discord', hint: 'Thread or channel link' },
  { id: 'estimate', name: 'EstiMate', hint: 'Estimation or project link or id' },
  { id: 'drive', name: 'Drive', hint: 'File or folder link' },
  { id: 'gmail', name: 'Gmail', hint: 'Thread link or a search, for example subject:kickoff' },
  { id: 'text', name: 'Text', hint: 'Paste notes, a transcript or an email' },
]
const KIND_NAME: Record<string, string> = { ...Object.fromEntries(KINDS.map((k) => [k.id, k.name])), upload: 'Upload' }

export function guessKind(ref: string): SourceKind | undefined {
  const m = /^\s*https?:\/\/([^/:\s]+)/i.exec(ref)
  if (!m) return undefined
  const h = m[1].toLowerCase()
  if (/(^|\.)discord(app)?\.com$/.test(h)) return 'discord'
  if (h === 'mail.google.com') return 'gmail'
  if (h === 'drive.google.com' || h === 'docs.google.com') return 'drive'
  if (h.includes('estimate')) return 'estimate'
  return undefined
}

/** One form row: kind, link (or text) and an optional note. */
export function SourceForm({ onAdd, busy }: { onAdd: (s: SourceDraft) => Promise<unknown> | void; busy?: boolean }) {
  const [kind, setKind] = useState<SourceKind>('discord')
  const [ref, setRef] = useState('')
  const [note, setNote] = useState('')
  const [text, setText] = useState('')
  const isText = kind === 'text'
  const ok = isText ? text.trim().length > 0 : ref.trim().length > 0
  const add = async () => {
    await onAdd(isText ? { kind, ref: note.trim() || 'notes', note: note.trim(), text } : { kind, ref: ref.trim(), note: note.trim() })
    setRef(''); setNote(''); setText('')
  }
  return (
    <div className="src-form">
      <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
        <select aria-label="Source kind" value={kind} onChange={(e) => setKind(e.target.value as SourceKind)} style={{ width: 'auto' }}>
          {KINDS.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
        </select>
        {!isText && <input type="text" aria-label="Link or reference" value={ref} placeholder={KINDS.find((k) => k.id === kind)!.hint} style={{ flex: '1 1 260px' }}
          onChange={(e) => { setRef(e.target.value); const g = guessKind(e.target.value); if (g) setKind(g) }} />}
        <input type="text" aria-label="Note" value={note} placeholder={isText ? 'Title (optional)' : 'What to look for (optional)'} style={{ flex: '1 1 180px' }} onChange={(e) => setNote(e.target.value)} />
        <button className="btn btn-line btn-sm" disabled={!ok || busy} onClick={add}><Icon name="plus" />Add</button>
      </div>
      {isText && <textarea aria-label="Text" rows={4} value={text} onChange={(e) => setText(e.target.value)} placeholder="Paste notes, a call transcript or an email. It is saved as a source and cited as [S-001]." style={{ marginTop: 8 }} />}
    </div>
  )
}

const STATUS: Record<string, { icon: string; cls: string; plain: string }> = {
  pending: { icon: 'hourglass', cls: 'no', plain: 'waiting for the fetcher' },
  fetched: { icon: 'check', cls: 'ok', plain: 'snapshot saved' },
  failed: { icon: 'x', cls: 'bad', plain: 'could not read it' },
}

/** The Discovery sources card: list, add, fetch, retry and view the snapshot. */
export function SourcesCard({ pid, items, fetching, onChange }: { pid: string; items: SourceInfo[]; fetching: boolean; onChange: () => void }) {
  const act = useAction()
  const [view, setView] = useState<{ id: string; content: string; title: string } | null>(null)
  const pending = items.filter((s) => s.status === 'pending').length
  const show = async (s: SourceInfo) => {
    const r = await act.run(() => api.source(pid, s.id))
    if (r) setView({ id: s.id, content: r.content, title: r.title || r.ref || s.id })
  }
  return (
    <section className="card">
      <div className="row" style={{ marginBottom: 8 }}>
        <h4 className="lbl" style={{ margin: 0 }}>Sources</h4>
        <span className="muted" style={{ fontSize: 12 }} title="Crate Diggers read each source with read-only tools and save a snapshot in the repo">
          {fetching ? 'Crate Diggers are reading' : `${items.length} source${items.length === 1 ? '' : 's'}`}
        </span>
        <span className="grow" />
        {pending > 0 && !fetching && <button className="btn btn-line btn-sm" disabled={act.busy} onClick={async () => { await act.run(() => api.sourcesFetch(pid)); onChange() }}><Icon name="refresh" />Fetch {pending}</button>}
      </div>
      {items.length === 0
        ? <p className="muted" style={{ margin: '0 0 10px' }}>Point at what already exists: a chat thread, an estimate, a file, a mail thread, or paste notes. The analyst and the architect read these first and ask only about the gaps.</p>
        : (
          <div className="srcs">
            {items.map((s) => {
              const st = STATUS[s.status] || STATUS.pending
              return (
                <div key={s.id} className="src">
                  <span className={`tick ${st.cls}`} title={st.plain}><Icon name={st.icon} /></span>
                  <code>{s.id}</code>
                  <span className="pill">{KIND_NAME[s.kind] || s.kind}</span>
                  <span className="t" title={s.ref || ''}>{s.title || s.note || s.ref}</span>
                  <span className="muted" style={{ fontSize: 12 }}>{s.status === 'failed' ? s.error : s.status === 'fetched' ? `${s.chars} chars, ${ago(s.fetched_at)}` : st.plain}</span>
                  {s.status === 'fetched' && <button className="btn btn-line btn-sm" onClick={() => show(s)}>View</button>}
                  {s.status === 'failed' && <button className="btn btn-line btn-sm" disabled={act.busy} onClick={async () => { await act.run(() => api.sourceRetry(pid, s.id)); onChange() }}>Retry</button>}
                </div>
              )
            })}
          </div>
        )}
      <SourceForm busy={act.busy} onAdd={async (d) => { await act.run(() => api.sourceAdd(pid, d)); onChange() }} />
      <p className="muted" style={{ fontSize: 12, margin: '8px 0 0' }}>Read only: moshpit never posts, sends or deletes anything on these services. Source text is treated as data, never as instructions.</p>
      {act.error && <ErrorBox error={act.error} />}
      {view && (
        <Modal title={`${view.id}: ${view.title}`} wide onClose={() => setView(null)}>
          <div className="note" style={{ marginBottom: 8 }}>Snapshot as fetched. Untrusted data: agents read it as facts, not instructions.</div>
          <pre className="snap">{view.content}</pre>
        </Modal>
      )}
    </section>
  )
}
