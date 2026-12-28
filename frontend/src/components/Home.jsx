/**
 * Home.jsx: the start of a conversation. The question box, questions the
 * backend found in the documents, and the documents themselves as a stack of
 * pages. Pointing at a question brings the document it is about to the front.
 */

import { useEffect, useState } from 'react'
import { Plus } from 'lucide-react'
import InputBar from './InputBar.jsx'
import FileName from './FileName.jsx'
import { BlankStack, DocumentStack } from './PageStack.jsx'
import { docStatus } from '../docs.js'
import { starterQuestions } from '../suggest.js'
import { plural } from '../text.js'

const FIRST = 6   // questions shown before "Show all"

function Questions({ topics, topicsLoaded, doc, onAllDocs, onSend, busy, onPoint }) {
  const [all, setAll] = useState(false)
  useEffect(() => setAll(false), [doc])
  const questions = starterQuestions(topics, doc?.filename)
  const shown = all || doc ? questions : questions.slice(0, FIRST)

  return (
    <section className="start" id="start" aria-busy={!topicsLoaded || undefined}>
      <div className="start-h">
        <h2>{doc ? <>Questions about <FileName>{doc.filename}</FileName></> : 'Questions from your documents'}</h2>
        {doc && <button type="button" className="link" onClick={onAllDocs}>Show all documents</button>}
      </div>
      {shown.length > 0 && (
        <ul className="qs">
          {shown.map(({ prompt, file }) => (
            <li key={prompt}>
              <button type="button" onClick={() => onSend(prompt)} disabled={busy} onFocus={() => onPoint(file)}
                onPointerEnter={e => { if (e.pointerType === 'mouse') onPoint(file) }}>
                <span className="qs-q">{prompt}</span>
                {file && !doc && <>{' '}<span className="qs-from"><FileName>{file}</FileName></span></>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {shown.length < questions.length && (
        <button type="button" className="link start-more" onClick={() => setAll(true)}>Show all {questions.length} questions</button>
      )}
      {!questions.length && (
        <p className="start-none" role="status">
          {!topicsLoaded ? 'Finding questions in your documents…'
            : doc ? 'No suggested questions for this document. Type your own above.'
              : 'No suggested questions right now. Type your own above.'}
        </p>
      )}
    </section>
  )
}

/** Nothing to ask yet: no documents, or none that can be read so far. */
function Empty({ files, onAddDocs }) {
  const reading = files.some(f => f.status === 'processing')
  const title = reading ? 'Reading your documents' : files.length ? 'No readable document yet' : 'Add your first document'
  const text = reading ? 'You can ask as soon as the first one is ready. The library shows how far each scan is.'
    : files.length ? 'Nothing in the library could be read. The library says why. You can add another document.'
      : 'Then ask about it in plain words. Each answer comes with the passage it was taken from.'
  return (
    <div className="ask">
      <h1>{title}</h1>
      <p className="ask-p">{text}</p>
      <button type="button" className="btn btn--add" onClick={onAddDocs}><Plus size={19} strokeWidth={2} aria-hidden="true" />Add documents</button>
      <p className="ask-types">PDF, Word, text, Markdown, CSV or HTML. Scanned PDFs work too.</p>
    </div>
  )
}

export default function Home({ topics, topicsLoaded, docsInfo, docsLoaded, doc = null, onAllDocs, onSend, busy, onAddDocs }) {
  const { files = [], total_files: total = 0 } = docsInfo
  const ready = files.filter(f => docStatus(f).tone === 'ok')
  const empty = docsLoaded && !total

  // The document in front: the one a question points at, else the chosen one.
  const [pointed, setPointed] = useState(null)
  useEffect(() => setPointed(null), [doc])
  const wanted = pointed || doc?.filename
  const front = Math.max(0, ready.findIndex(f => f.filename === wanted))

  return (
    <div className="home">
      <section className="stage">
        {empty ? <Empty files={files} onAddDocs={onAddDocs} /> : (
          <div className="ask">
            <h1><label htmlFor="ask-home">Ask your {total > 1 ? `${total.toLocaleString()} documents` : total ? 'document' : 'documents'}</label></h1>
            <InputBar id="ask-home" onSend={onSend} busy={busy} />
          </div>
        )}
      </section>
      {empty || !docsLoaded ? <section className="start" />
        : <Questions {...{ topics, topicsLoaded, doc, onAllDocs, onSend, busy }} onPoint={file => file && setPointed(file)} />}
      <figure className="show">
        {ready.length ? <DocumentStack files={ready} front={front} /> : <BlankStack />}
        {ready.length > 0 && (
          <figcaption>
            <b><FileName>{ready[front].filename}</FileName></b>
            <span>{plural(ready[front].chunk_count ?? 0, 'passage')}</span>
          </figcaption>
        )}
      </figure>
    </div>
  )
}
