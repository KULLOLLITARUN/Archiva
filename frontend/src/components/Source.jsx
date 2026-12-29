/**
 * Source.jsx: the passages behind the selected answer, one page at a time, with
 * the words the answer shares with the page marked. A column beside the
 * conversation; on phones App puts it inside the turn, under the answer.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import FileName from './FileName.jsx'
import PdfPage from './PdfPage.jsx'
import { BlankStack, FacingStack } from './PageStack.jsx'
import { buildEvidence, highlight } from '../evidence.js'
import { reducedMotion } from '../motion.js'
import { unwrap } from '../text.js'

const ICON = { size: 20, strokeWidth: 1.8, className: 'ico', 'aria-hidden': true }

const NOTHING = {
  waiting: 'The passages will appear here with the answer.',
  error: 'Nothing was generated, so there is no passage to show.',
  notfound: 'No passage supported an answer, so there is nothing to show here.',
  other: 'This answer cites no source, so there is no passage to compare it with.',
}

function Passage({ p, answer, weak }) {
  const parts = useMemo(() => {
    // Passages mark what was left out with " … "; that is a break on the page too.
    const text = unwrap(p.text).replace(/\s+…\s+/g, '\n…\n') + (p.truncated ? '…' : '')
    return highlight(text, answer)
  }, [p.text, p.truncated, answer])
  const marked = parts.some(x => x.mark)

  return (
    <>
      <FacingStack behind={3}>
        <blockquote key={p.n} className={`face psg${weak ? ' unproven' : ''}`} data-n={p.n}>
          {parts.map((s, i) => (s.mark ? <mark key={i}>{s.text}</mark> : <span key={i}>{s.text}</span>))}
        </blockquote>
      </FacingStack>
      <p className="key">
        {!marked ? 'None of the answer’s own words were found on this page.'
          : weak ? 'Grey marks words the answer shares with this page. They don’t prove the answer.'
            : 'Yellow marks the words the answer shares with this page.'}
      </p>
    </>
  )
}

function Turner({ i, count, onTurn }) {
  // aria-disabled, not disabled: the button keeps the keyboard focus at the last page.
  const step = (label, to, Icon) => (
    <button type="button" className="round" aria-label={label} aria-disabled={to < 1 || to > count || undefined}
      onClick={() => { if (to >= 1 && to <= count) onTurn(to) }}><Icon {...ICON} /></button>
  )
  return (
    <div className="turner">
      {step('Previous passage', i, ChevronLeft)}
      <span className="tabular">{i + 1} of {count}</span>
      {step('Next passage', i + 2, ChevronRight)}
    </div>
  )
}

/**
 * `n` is the passage to show (1-based). `jump` changes when a citation asked for
 * it: with `inline`, where the page is further down, that scrolls it into view.
 */
export default function Source({ message, waiting = false, n = 1, onTurn, inline = false, jump }) {
  const ref = useRef(null)
  const [pageOpen, setPageOpen] = useState(false)
  const ev = useMemo(() => (message ? buildEvidence(message) : null), [message])

  useEffect(() => {
    if (inline && jump) ref.current.scrollIntoView({ block: 'start', behavior: reducedMotion() ? 'auto' : 'smooth' })
  }, [inline, jump])

  const passages = ev?.passages || []
  const p = passages[n - 1] || passages[0]
  const why = p ? null : waiting ? 'waiting' : NOTHING[ev?.kind] ? ev.kind : 'other'
  if (inline && !p && !waiting) return null   // the answer right above already says so

  const weak = ev?.kind === 'unverified' || ev?.kind === 'unrecorded'

  return (
    <aside ref={ref} id="source" className={`src${inline ? ' src--inline' : ''}`} aria-label="Source">
      {!p ? (
        <div className="empty"><BlankStack busy={why === 'waiting'} /><p>{NOTHING[why]}</p></div>
      ) : (
        <>
          <div className="src-h" aria-live="polite">
            <span className="num big"><span className="sr">Source </span>{p.n}</span>
            <h2><FileName>{p.filename}</FileName></h2>
            <div className="src-m">
              {/* Matches are ranked against each other, so one alone has no rank to show. */}
              <p>{[p.page != null && `Page ${p.page}`, passages.length > 1 && p.relLabel].filter(Boolean).join(', ')}</p>
              {passages.length > 1 && <Turner i={p.n - 1} count={passages.length} onTurn={onTurn} />}
              {p.type === 'pdf' && p.fileId && p.page != null && (
                <button type="button" className="link" onClick={() => setPageOpen(true)}>Open the PDF page</button>
              )}
            </div>
          </div>
          <Passage p={p} answer={message.content || ''} weak={weak} />
          {/* In the body: this column has a perspective, which would hold a fixed dialog inside it. */}
          {pageOpen && createPortal(
            <PdfPage passage={p} answer={message.content || ''} weak={weak} onClose={() => setPageOpen(false)} />, document.body)}
        </>
      )}
    </aside>
  )
}
