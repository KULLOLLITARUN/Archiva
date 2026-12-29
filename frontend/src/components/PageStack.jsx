/**
 * PageStack.jsx: the stack of pages, in 3D with CSS alone.
 *
 * On the home page each sheet is a document showing its real opening lines, and
 * the one you point at comes to the front. In a conversation the stack turns to
 * face you with the cited passage on its front page. The sheets carry nothing a
 * screen reader needs: every name and passage is also written out as text.
 */

import { pageOf } from '../text.js'
import FileName from './FileName.jsx'

const MAX_SHEETS = 5   // deeper ones would be hidden anyway

const at = k => ({ '--k': k, zIndex: MAX_SHEETS + 1 - k })

function Page({ file }) {
  const { title, paragraphs } = pageOf(file.preview)
  return (
    <div className="face">
      <span className="fname"><FileName>{file.filename}</FileName></span>
      {title && <b className="title">{title}</b>}
      {paragraphs.map((p, i) => <p key={i}>{p}</p>)}
    </div>
  )
}

/** One sheet per document, `front` first and the rest behind it in library order. */
export function DocumentStack({ files, front }) {
  return (
    <div className="stack" aria-hidden="true">
      {files.map((f, i) => {
        const k = (i - front + files.length) % files.length
        return k < MAX_SHEETS && <div key={f.file_id} className="sheet" style={at(k)}><Page file={f} /></div>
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
