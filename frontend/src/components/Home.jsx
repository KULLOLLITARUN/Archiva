/**
 * Home.jsx: the start of a conversation. The question box, questions the
 * backend found in the documents, and the documents themselves as a stack of
 * pages. Pointing at a question brings the document it is about to the front.
 * A document being added lands on the stack and is read there.
 */

import { useEffect, useState } from 'react'
import { Plus } from 'lucide-react'
import InputBar from './InputBar.jsx'
import FileName from './FileName.jsx'
import { BlankStack, DocumentStack } from './PageStack.jsx'
import { docStatus, incomingDoc, isBeingReadAgain } from '../docs.js'
import { starterQuestions } from '../suggest.js'
import { plural } from '../text.js'

const FIRST = 6   // questions shown before "Show all"

function Questions({ topics, topicsLoaded, doc, only, asking, onGetQuestions, onAllDocs, onSend, busy, onPoint }) {
  const [all, setAll] = useState(false)
  useEffect(() => setAll(false), [doc])
  const questions = starterQuestions(topics, doc?.filename)
  const shown = all || doc ? questions : questions.slice(0, FIRST)

  // The button is about one document: the picked one, or the only one there is.
  const target = doc || only
  const state = (target && asking[target.file_id]) || {}
  const has = target ? starterQuestions(topics, target.filename).length > 0 : false
  const get = () => { setAll(true); onGetQuestions(target.file_id) }

  return (
    <section className="start" id="start" aria-busy={!topicsLoaded || undefined}>
      <div className="start-h">
        <h2>{doc ? <>Questions about <FileName>{doc.filename}</FileName></> : 'Questions from your documents'}</h2>
        {doc && <button type="button" className="link" onClick={onAllDocs}>Show all documents</button>}
      </div>
      {shown.length > 0 && (
        <ul className="qs" onPointerLeave={() => onPoint(null)}>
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
      {!questions.length && !state.busy && !state.error && (
        <p className="start-none" role="status">
          {!topicsLoaded ? 'Finding questions in your documents…'
            : doc ? 'No suggested questions for this document. Type your own above.'
              : 'No suggested questions right now. Type your own above.'}
        </p>
      )}
      {target && topicsLoaded && (
        <div className="start-get">
          {state.busy && <p role="status">Finding questions in <FileName>{target.filename}</FileName>…</p>}
          {state.error && <p role="alert">{state.error}</p>}
          <button type="button" className="start-btn" onClick={get} disabled={state.busy}>
            {state.error ? 'Try again' : has ? 'Get more questions' : 'Get questions'}
          </button>
        </div>
      )}
    </section>
  )
}

/** Nothing to ask yet: no documents, or none that can be read so far. */
function Empty({ files, incoming, onAddDocs }) {
  const several = incoming?.count > 1
  const title = incoming ? `Reading your ${several ? 'documents' : 'document'}` : files.length ? 'No readable document yet' : 'Add your first document'
  const text = incoming ? `You can ask as soon as ${several ? 'the first one' : 'it'} is ready.`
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

export default function Home({ topics, topicsLoaded, asking = {}, onGetQuestions, docsInfo, docsLoaded, sending = [], doc = null, onAllDocs, onSend, busy, onAddDocs }) {
  const { files = [], total_files: total = 0 } = docsInfo
  const ready = files.filter(f => docStatus(f).tone === 'ok')
  const empty = docsLoaded && !total
  const incoming = incomingDoc(files, sending)
  // With nothing else to show, a scan that failed stays on the stack, greyed.
  const failed = !incoming && !ready.length && files.find(f => f.status === 'failed')
  const arriving = incoming || (failed ? { name: failed.filename, state: 'failed', page: 0, text: docStatus(failed).text } : null)

  // The document in front: the one just picked or pointed at, else the one on
  // its way in, which stays there once it is ready.
  const [pointed, setPointed] = useState(null)
  const [latest, setLatest] = useState(null)
  const name = incoming?.name
  useEffect(() => { if (name) { setLatest(name); setPointed(null) } }, [name])
  useEffect(() => setPointed(doc?.filename || null), [doc])
  const wanted = pointed || doc?.filename || latest
  const front = Math.max(0, ready.findIndex(f => f.filename === wanted))
  const behind = Boolean(pointed) && ready.length > 0
  const shown = arriving && !behind ? { name: arriving.name, text: arriving.text }
    : ready.length ? { name: ready[front].filename, text: isBeingReadAgain(ready[front]) ? docStatus(ready[front]).text.replace('Ready. ', '') : plural(ready[front].chunk_count ?? 0, 'passage') } : null
  // Leaving the questions (null) only matters while there is something to go back to.
  const point = file => { if (file || incoming) setPointed(file) }

  return (
    <div className="home">
      <section className="stage">
        {empty ? <Empty files={files} incoming={incoming} onAddDocs={onAddDocs} /> : (
          <div className="ask">
            <h1><label htmlFor="ask-home">Ask your {total > 1 ? `${total.toLocaleString()} documents` : total ? 'document' : 'documents'}</label></h1>
            <InputBar id="ask-home" onSend={onSend} busy={busy} />
            <p className="ask-more">
              {incoming && total > 0 && (incoming.count > 1
                ? `${incoming.count} documents are still being read. You can already ask about the rest.`
                : <>“<FileName>{incoming.name}</FileName>” is still being read. You can already ask about the rest.</>)}
            </p>
          </div>
        )}
      </section>
      {empty || !docsLoaded ? <section className="start" />
        : <Questions {...{ topics, topicsLoaded, doc, asking, onGetQuestions, onAllDocs, onSend, busy }}
          only={ready.length === 1 ? ready[0] : null} onPoint={point} />}
      <figure className="show">
        {shown ? <DocumentStack files={ready} front={front} incoming={arriving} behind={behind} /> : <BlankStack />}
        {shown && (
          <figcaption>
            <b><FileName>{shown.name}</FileName></b>
            <span className="tabular">{shown.text}</span>
          </figcaption>
        )}
      </figure>
    </div>
  )
}
