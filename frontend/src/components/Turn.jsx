/**
 * Turn.jsx: one question and its answer.
 *
 * The question is a heading and the answer is plain text under it. Anything the
 * reader must know before trusting the answer stands above it; what it passed
 * stands below, with the full list one click away. Which of the two an answer
 * gets is decided in evidence.js.
 */

import { useEffect, useId, useMemo, useState } from 'react'
import { AlertTriangle, Check, Info } from 'lucide-react'
import { answerHtml } from '../citations.js'
import { buildEvidence, verdict } from '../evidence.js'
import { plural } from '../text.js'

const ICON = { size: 19, strokeWidth: 1.8, className: 'ico', 'aria-hidden': true }
const CHECK_ICON = { ok: Check, warn: AlertTriangle, bad: AlertTriangle, info: Info, note: Info }

const notCovered = n => (n === 1 ? 'your document doesn’t' : n > 1 ? `none of your ${n} documents` : 'none of your documents')

/** Shown until the first token arrives. The backend doesn't report live
 *  progress, so this says what happens and how long it's been, no more. */
function Waiting({ docCount }) {
  const [elapsed, setElapsed] = useState(0)
  useEffect(() => {
    const t0 = Date.now()
    const id = setInterval(() => setElapsed(Math.floor((Date.now() - t0) / 1000)), 1000)
    return () => clearInterval(id)
  }, [])
  return (
    <div className="body">
      <p>
        <span role="status">Searching your {docCount > 1 ? `${docCount} documents` : docCount ? 'document' : 'documents'}…</span>
        {/* outside the status: a screen reader would read out every second */}
        {elapsed >= 2 && <span className="soft tabular" aria-hidden="true"> {elapsed} s</span>}
      </p>
      <p className="soft">The answer is checked against its sources before you see it.</p>
    </div>
  )
}

function Notice({ tone, title, text }) {
  const Icon = CHECK_ICON[tone]
  return <div className={`flag ${tone}`}><Icon {...ICON} /><p><b>{title}.</b> {text}</p></div>
}

function Checks({ ev, passed, onShowSource }) {
  const items = ev.confidence == null ? ev.checks
    : [...ev.checks, { state: 'info', label: 'Confidence', meta: `${Math.round(ev.confidence * 100)}%` }]
  return (
    <div className="checks">
      {items.length > 0 && (
        <details>
          <summary>
            {passed && <span className="ok"><Check {...ICON} />{passed}</span>}
            <span className="link">What was checked</span>
          </summary>
          <ul>
            {items.map(c => {
              const state = c.state === 'warn' && ev.kind === 'unverified' ? 'bad' : c.state
              const Icon = CHECK_ICON[state]
              return <li key={c.label} className={state}><Icon {...ICON} /><span>{c.label}{c.meta && `, ${c.meta}`}</span></li>
            })}
          </ul>
        </details>
      )}
      {onShowSource && (
        <button type="button" className="link" onClick={onShowSource}>
          Show its {ev.passages.length === 1 ? 'source' : plural(ev.passages.length, 'source')}
        </button>
      )}
    </div>
  )
}

// The backend's messages also stand alone (API, export), so they open with "No
// answer was generated:". Here the bold "No answer." has just said that.
function withoutLeadIn(content) {
  const rest = content.replace(/^No answer was generated:\s*/, '')
  return rest.charAt(0).toUpperCase() + rest.slice(1)
}

function Answer({ message, docCount, sourceShown, onSelect, onCite }) {
  const { id, content, sources = [], streaming } = message
  const ev = useMemo(() => (streaming ? null : buildEvidence(message)), [message, streaming])
  const html = useMemo(() => answerHtml(content, sources, { answerId: id, streaming }), [content, sources, id, streaming])

  if (streaming && !content) return <Waiting docCount={docCount} />

  if (ev?.kind === 'notfound') {
    return (
      <div className="body">
        <p><strong>Not in your documents.</strong> Archiva answers only from what you&rsquo;ve loaded,
          and {notCovered(docCount)} cover this.</p>
      </div>
    )
  }
  if (ev?.kind === 'error') {
    return <div className="body"><p><strong>No answer.</strong> {withoutLeadIn(content)}</p></div>
  }

  const onClick = e => {
    const cite = e.target.closest('.cite')
    if (cite) onCite?.(id, cite.dataset.ns.split(' ').map(Number))
  }
  const { notices, passed } = ev ? verdict(message, ev) : { notices: [], passed: '' }

  return (
    <>
      {notices.map(n => <Notice key={n.title} {...n} />)}
      <div className={`body${streaming ? ' streaming' : ''}`} onClick={onClick} dangerouslySetInnerHTML={{ __html: html }} />
      {ev && <Checks ev={ev} passed={passed} onShowSource={ev.passages.length && !sourceShown && onSelect ? () => onSelect(id) : null} />}
    </>
  )
}

/** `children` is the source, shown inside the turn where there is no column for it. */
export default function Turn({ question, answer, children, ...rest }) {
  const heading = useId()
  return (
    <section className="turn" aria-labelledby={heading} aria-busy={answer?.streaming || undefined}>
      <h2 id={heading} tabIndex={-1}>{question.content}</h2>
      {answer && <Answer message={answer} {...rest} />}
      {children}
    </section>
  )
}
