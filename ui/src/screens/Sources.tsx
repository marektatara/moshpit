import { useState } from 'react'
import { api, type SourceDraft, type SourceInfo, type SourceKind, type SourceKindInfo } from '../api'
import { Icon } from '../lib/avatar'
import { ErrorBox, Modal, ago, useAction } from '../ui'

/** Where a source can come from: the project's kinds (.moshpit/discovery/sources.yaml) from the API, plus
 *  upload and text. Linked kinds are read by the source fetcher (Crate Diggers) with read tools only. */
export const FALLBACK_KINDS: SourceKindInfo[] = [
  { id: 'web', name: 'Web page', hint: 'A public link (no login)' },
  { id: 'text', name: 'Text', hint: 'Paste notes, a transcript or an email', builtin: true },
]

/** Kinds a human can add from the form: everything except upload (that is the Attach file button). */
export const formKinds = (kinds: SourceKindInfo[]) => kinds.filter((k) => k.id !== 'upload')

export function guessKind(ref: string, kinds: SourceKindInfo[]): string | undefined {
  const m = /^\s*https?:\/\/([^/:\s]+)/i.exec(ref)
  if (!m) return undefined
  const h = m[1].toLowerCase()
  const byHost = kinds.find((k) => (k.hosts || []).some((x) => h === x || h.endsWith('.' + x)))
  if (byHost) return byHost.id
  const byWord = kinds.find((k) => (k.host_words || []).some((w) => h.includes(w)))
  if (byWord) return byWord.id
  return kinds.some((k) => k.id === 'web') ? 'web' : undefined
}

export const kindName = (kinds: SourceKindInfo[], id: string) => kinds.find((k) => k.id === id)?.name || (id === 'upload' ? 'Upload' : id)

/** One form row: kind, link (or text) and an optional note. */
export function SourceForm({ kinds, onAdd, busy }: { kinds: SourceKindInfo[]; onAdd: (s: SourceDraft) => Promise<unknown> | void; busy?: boolean }) {
  const list = formKinds(kinds.length ? kinds : FALLBACK_KINDS)
  const [kind, setKind] = useState<SourceKind>(list[0].id)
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
          {list.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
        </select>
        {!isText && <input type="text" aria-label="Link or reference" value={ref} placeholder={list.find((k) => k.id === kind)?.hint || 'Link or reference'} style={{ flex: '1 1 260px' }}
          onChange={(e) => { setRef(e.target.value); const g = guessKind(e.target.value, list); if (g) setKind(g) }} />}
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
export function SourcesCard({ pid, items, kinds, fetching, onChange }: { pid: string; items: SourceInfo[]; kinds: SourceKindInfo[]; fetching: boolean; onChange: () => void }) {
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
        ? <p className="muted" style={{ margin: '0 0 10px' }}>Point at what already exists: {formKinds(kinds).map((k) => k.name).join(', ')}. The analyst and the architect read these first and ask only about the gaps.</p>
        : (
          <div className="srcs">
            {items.map((s) => {
              const st = STATUS[s.status] || STATUS.pending
              return (
                <div key={s.id} className="src">
                  <span className={`tick ${st.cls}`} title={st.plain}><Icon name={st.icon} /></span>
                  <code>{s.id}</code>
                  <span className="pill">{kindName(kinds, s.kind)}</span>
                  <span className="t" title={s.ref || ''}>{s.title || s.note || s.ref}</span>
                  <span className="muted" style={{ fontSize: 12 }}>{s.status === 'failed' ? s.error : s.status === 'fetched' ? `${s.chars} chars, ${ago(s.fetched_at)}` : st.plain}</span>
                  {s.status === 'fetched' && <button className="btn btn-line btn-sm" onClick={() => show(s)}>View</button>}
                  {s.status === 'failed' && <button className="btn btn-line btn-sm" disabled={act.busy} onClick={async () => { await act.run(() => api.sourceRetry(pid, s.id)); onChange() }}>Retry</button>}
                </div>
              )
            })}
          </div>
        )}
      <SourceForm kinds={kinds} busy={act.busy} onAdd={async (d) => { await act.run(() => api.sourceAdd(pid, d)); onChange() }} />
      <p className="muted" style={{ fontSize: 12, margin: '8px 0 0' }}>Read only: moshpit never posts, sends or deletes anything on these services. Source text is treated as data, never as instructions. More kinds: add them to <code>.moshpit/discovery/sources.yaml</code>.</p>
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
