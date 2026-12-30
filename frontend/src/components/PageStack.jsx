/**
 * PageStack.jsx: the stack of pages, in 3D with CSS alone.
 *
 * On the home page each sheet is a document showing its real opening lines, and
 * the one you point at comes to the front. In a conversation the stack turns to
 * face you with the cited passage on its front page. The sheets carry nothing a
 * screen reader needs: every name and passage is also written out as text.
 */

import { useRef } from 'react'
import { pageOf } from '../text.js'
import FileName from './FileName.jsx'

const MAX_SHEETS = 5   // deeper ones would be hidden anyway

const at = k => ({ '--k': k, zIndex: MAX_SHEETS + 1 - k })

function Page({ file, light = false }) {
  const { title, paragraphs } = pageOf(file.preview)
  return (
    <div className="face">
      <span className="fname"><FileName>{file.filename}</FileName></span>
      {title && <b className="title">{title}</b>}
      {paragraphs.map((p, i) => <p key={i}>{p}</p>)}
      {light && <div className="light" />}
    </div>
  )
}

// Line lengths of a page not read yet, in percent; 0 starts a new paragraph.
const LINES = [62, 100, 94, 98, 71, 0, 48, 97, 100, 90, 55, 0, 40, 96, 88]

function Lines() {
  let y = .14, gap = false       // where a line is on the page, so it darkens as the light gets there
  return (
    <div className="lines">
      {LINES.map((w, i) => {
        if (!w) { gap = true; return null }
        y += gap ? .075 : .048
        const line = <i key={i} className={gap ? 'gap' : undefined} style={{ '--w': `${w}%`, '--at': (y * .88).toFixed(3) }} />
        gap = false
        return line
      })}
    </div>
  )
}

/** The page that was being read before `page`, once the server is past it; else 0. */
function useTurned(page) {
  const seen = useRef({ page, turned: 0 })
  if (seen.current.page !== page) seen.current = { page, turned: page > seen.current.page ? seen.current.page : 0 }
  return seen.current.turned
}

function TurnedSheet({ name }) {
  return (
    <div className="sheet turned" style={{ ...at(0), zIndex: MAX_SHEETS + 2 }}>
      <div className="face"><span className="fname"><FileName>{name}</FileName></span><Lines /></div>
    </div>
  )
}

/** A document in the library. A PDF read a second time, in detail, moves like one being read. */
function DocSheet({ file, k }) {
  const reading = k === 0 && file.reread?.state === 'reading'
  const turned = useTurned(reading && file.reread.progress ? file.reread.progress[0] + 1 : 0)
  return (
    <>
      <div className={`sheet${reading ? ' is-reading front' : ''}`} style={at(k)}><Page file={file} light={reading} /></div>
      {reading && turned > 0 && <TurnedSheet key={turned} name={file.filename} />}
    </>
  )
}

/**
 * The document on its way in (see incomingDoc in docs.js). It lands on the
 * stack, lifts gently while it waits, and is read under a moving light. The
 * page turns when the server says it has gone on to the next one.
 */
function IncomingSheets({ doc, k }) {
  const turned = useTurned(doc.page)
  const name = <span className="fname"><FileName>{doc.name}</FileName></span>
  return (
    <>
      <div className={`sheet incoming is-${doc.state}${k ? '' : ' front'}`} style={at(k)}>
        <div className="face" key={doc.page}>{name}<Lines /><div className="light" /></div>
      </div>
      {turned > 0 && k === 0 && <TurnedSheet key={turned} name={doc.name} />}
    </>
  )
}

/**
 * One sheet per document, `front` first and the rest behind it in library order.
 * `incoming` lies on top of them, or at the back while `behind`. Blank sheets
 * fill up a small library's stack, so one long document isn't a single page.
 */
export function DocumentStack({ files, front, incoming = null, behind = false }) {
  const on = incoming && !behind ? 1 : 0
  const used = files.length + (incoming ? 1 : 0)
  const more = incoming ? MAX_SHEETS : files.reduce((n, f) => n + (f.chunk_count || 1), 0)
  const blanks = Math.max(0, Math.min(MAX_SHEETS, more) - used)
  return (
    <div className="stack" aria-hidden="true">
      {incoming && <IncomingSheets key={incoming.name} doc={incoming} k={on ? 0 : Math.min(files.length, MAX_SHEETS - 1)} />}
      {Array.from({ length: blanks }, (_, i) => (
        <div key={i} className="sheet" style={at(used + i)}><div className="face" /></div>
      ))}
      {files.map((f, i) => {
        const k = (i - front + files.length) % files.length + on
        return k < MAX_SHEETS && <DocSheet key={f.file_id} file={f} k={k} />
      })}
    </div>
  )
}

/** Blank sheets, for when there is no page to show. `busy` leafs through them. */
export function BlankStack({ busy = false }) {
  return (
    <div className={`stack${busy ? ' busy' : ''}`} aria-hidden="true">
      {Array.from({ length: MAX_SHEETS }, (_, k) => <div key={k} className="sheet" style={at(k)}><div className="face" /></div>)}
    </div>
  )
}

/** A page facing the reader, with `behind` blank sheets at its back. */
export function FacingStack({ behind, children }) {
  return (
    <div className="stack facing">
      {Array.from({ length: behind }, (_, i) => (
        <div key={i} className="sheet" style={at(i + 1)} aria-hidden="true"><div className="face" /></div>
      ))}
      <div className="sheet front" style={at(0)}>{children}</div>
    </div>
  )
}
