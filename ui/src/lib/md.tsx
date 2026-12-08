import type { ReactNode } from 'react'

// A small markdown renderer for agent text: headings, lists, paragraphs, **bold**, *italic* and `code`.
// It builds React elements and never inserts HTML, so agent text cannot inject markup.

function inline(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = []
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)/g
  let last = 0, m: RegExpExecArray | null, i = 0
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const t = m[0]
    if (t.startsWith('**')) out.push(<b key={`${key}-${i++}`}>{t.slice(2, -2)}</b>)
    else if (t.startsWith('`')) out.push(<code key={`${key}-${i++}`}>{t.slice(1, -1)}</code>)
    else out.push(<i key={`${key}-${i++}`}>{t.slice(1, -1)}</i>)
    last = m.index + t.length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

type Block = { kind: 'p' | 'h' | 'ul' | 'ol'; lines: string[]; depth?: number[] }

function blocks(src: string): Block[] {
  const out: Block[] = []
  let cur: Block | null = null
  for (const raw of src.replace(/\r/g, '').split('\n')) {
    const line = raw.trimEnd()
    const ul = /^(\s*)[-*•] +(.*)$/.exec(line), ol = /^(\s*)\d+[.)] +(.*)$/.exec(line), h = /^#{1,6} +(.*)$/.exec(line)
    if (!line.trim()) { cur = null; continue }
    if (h) { out.push({ kind: 'h', lines: [h[1]] }); cur = null; continue }
    const item = ul ?? ol
    if (item) {
      const kind = ul ? 'ul' : 'ol'
      if (!cur || cur.kind !== kind) { cur = { kind, lines: [], depth: [] }; out.push(cur) }
      cur.lines.push(item[2]); cur.depth!.push(Math.min(2, Math.floor(item[1].length / 2)))
      continue
    }
    if (cur && (cur.kind === 'ul' || cur.kind === 'ol') && /^\s+/.test(raw)) { cur.lines[cur.lines.length - 1] += ' ' + line.trim(); continue }
    if (!cur || cur.kind !== 'p') { cur = { kind: 'p', lines: [] }; out.push(cur) }
    cur.lines.push(line)
  }
  return out
}

export function Md({ text, className }: { text?: string | null; className?: string }) {
  if (!text) return null
  return (
    <div className={`md ${className ?? ''}`}>
      {blocks(text).map((b, n) => {
        const k = `b${n}`
        if (b.kind === 'h') return <p key={k}><b>{inline(b.lines[0], k)}</b></p>
        if (b.kind === 'p') return <p key={k}>{b.lines.flatMap((l, j) => [...(j ? [<br key={`${k}-br${j}`} />] : []), ...inline(l, `${k}-${j}`)])}</p>
        const items = b.lines.map((l, j) => <li key={`${k}-${j}`} style={b.depth![j] ? { marginLeft: b.depth![j] * 16 } : undefined}>{inline(l, `${k}-${j}`)}</li>)
        return b.kind === 'ul' ? <ul key={k}>{items}</ul> : <ol key={k}>{items}</ol>
      })}
    </div>
  )
}
