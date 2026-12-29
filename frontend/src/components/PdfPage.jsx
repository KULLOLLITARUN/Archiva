/**
 * PdfPage.jsx: the real page of the PDF a passage came from, scrolled to the
 * words the answer shares with the passage.
 *
 * The server marks only words whose place on the page is certain
 * (ingestion/pdf_page.py), so there can be fewer marks than beside the answer,
 * or none. The line under the title says which.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import Modal from './Modal.jsx'
import { apiFindMarks, pdfPageUrl } from '../api.js'
import { highlight } from '../evidence.js'

const ICON = { size: 20, strokeWidth: 1.8, className: 'ico', 'aria-hidden': true }

function legend(info, { cited, weak, marked }) {
  if (!cited) return 'The passage is on another page, so nothing is marked here.'
  if (!info.has_text) return 'This page is a picture, so words can’t be marked on it.'
  if (!marked) return 'None of the answer’s own words are in this passage, so nothing is marked.'
  if (!info.marks.length) return 'The words could not be placed on this page, so nothing is marked.'
  return weak ? 'Grey marks words the answer shares with the passage. They don’t prove the answer.'
    : 'Yellow marks the words the answer shares with the passage.'
}

export default function PdfPage({ passage, answer, weak, onClose }) {
  const [number, setNumber] = useState(passage.page)
  const [state, setState] = useState({})      // { number, info } or { number, error }
  const [broken, setBroken] = useState(null)  // the page whose picture failed to load
  const pageRef = useRef(null)
  const cited = number === passage.page
  const parts = useMemo(() => highlight(passage.text, answer), [passage.text, answer])
  const marked = parts.some(p => p.mark)

  useEffect(() => {
    const stop = new AbortController()
    apiFindMarks(passage.fileId, number, cited ? parts : [], stop.signal)
      .then(info => setState({ number, info }))
      .catch(err => { if (!stop.signal.aborted) setState({ number, error: err.message }) })
    return () => stop.abort()
  }, [passage.fileId, number, cited, parts])

  const info = state.number === number ? state.info : null
  const error = (state.number === number && state.error) || (broken === number && 'This page could not be drawn.')
  const total = state.info?.pages

  // The page has its size before its picture arrives, so this doesn't have to wait.
  useEffect(() => {
    if (!info) return
    const first = pageRef.current?.querySelector('i')
    if (first) first.scrollIntoView({ block: 'center', inline: 'nearest' })
    else pageRef.current?.scrollIntoView({ block: 'start' })
  }, [info])

  const step = (label, to, Icon) => (
    <button type="button" className="round" aria-label={label} aria-disabled={to < 1 || to > total || undefined}
      onClick={() => { if (to >= 1 && to <= total) setNumber(to) }}><Icon {...ICON} /></button>
  )

  return (
    <Modal title={passage.filename} className="dlg--page" onClose={onClose}
      sub={<span aria-live="polite">{info && !error ? legend(info, { cited, weak, marked }) : error ? `Page ${number}` : 'Opening the page…'}</span>}
      actions={total > 0 && (
        <div className="turner">
          {step('Previous page', number - 1, ChevronLeft)}
          <span className="tabular">Page {number} of {total}</span>
          {step('Next page', number + 1, ChevronRight)}
        </div>
      )}>
      {error ? <p className="pdfp-none" role="alert">{error}</p> : info && (
        <div ref={pageRef} className={`pdfp${weak ? ' unproven' : ''}`} style={{ aspectRatio: `${info.width} / ${info.height}` }}>
          <img src={pdfPageUrl(passage.fileId, number)} alt={`Page ${number} of ${passage.filename}`} onError={() => setBroken(number)} />
          <div className="pdfp-m">
            {info.marks.map(([x, y, w, h], i) => (
              <i key={i} style={{ left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${h * 100}%` }} />
            ))}
          </div>
        </div>
      )}
    </Modal>
  )
}
