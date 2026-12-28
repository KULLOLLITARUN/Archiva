/** ChatWindow.jsx: the scrolling middle. Home when empty, else the questions and
 *  answers, with "Ask next" questions under the latest finished answer. */

import { useLayoutEffect, useMemo, useRef } from 'react'
import Home from './Home.jsx'
import Turn from './Turn.jsx'
import { nextQuestions } from '../suggest.js'
import { isFailedAnswer } from '../evidence.js'

/** [question, answer, question, answer] as [{ question, answer }]. */
function toTurns(messages) {
  const turns = []
  for (const m of messages) {
    if (m.role === 'user') turns.push({ question: m })
    else if (turns.length) turns.at(-1).answer = m
  }
  return turns
}

function AskNext({ items, onSend, busy }) {
  return (
    <div className="after" role="group" aria-label="Ask next">
      <h3>Ask next</h3>
      <ul className="qs">
        {items.map(({ prompt }) => (
          <li key={prompt}>
            <button type="button" onClick={() => onSend(prompt)} disabled={busy}><span className="qs-q">{prompt}</span></button>
          </li>
        ))}
      </ul>
    </div>
  )
}

export default function ChatWindow({
  messages, onSend, busy, topics = [], docsInfo, selectedId = null, sourceOpen = true, inlineSource = null, onSelect, onCite, home,
}) {
  const scrollRef = useRef(null)
  const turns = toTurns(messages)
  const last = messages.at(-1)
  // Not after a failed request: if the provider is down, the next question would fail too.
  const showNext = last?.role === 'bot' && !last.streaming && !isFailedAnswer(last) && !busy
  const next = useMemo(() => (showNext ? nextQuestions(topics, messages) : []), [showNext, topics, messages])

  // A new question goes to the top of the window and stays there while its answer
  // is written, so it is read from its first line. Scrolling away stops that.
  const kept = useRef({ id: null, moved: false })
  const lastId = turns.at(-1)?.question.id
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (kept.current.id !== lastId) kept.current = { id: lastId, moved: false }
    if (kept.current.moved) return
    const turn = [...el.querySelectorAll('.turn')].at(-1)
    el.scrollTop = turn && turns.length > 1 ? turn.offsetTop + 2 : 0   // past the line between turns
    // Asking from a button that is now gone leaves the focus nowhere.
    if (turn && document.activeElement === document.body) turn.querySelector('h2').focus({ preventScroll: true })
  }, [lastId, last?.content, last?.streaming]) // eslint-disable-line react-hooks/exhaustive-deps
  const leave = () => { kept.current.moved = true }

  if (!turns.length) {
    return <div className="scroll" ref={scrollRef}><Home topics={topics} docsInfo={docsInfo} onSend={onSend} busy={busy} {...home} /></div>
  }
  return (
    <div className="scroll" ref={scrollRef} onWheel={leave} onTouchMove={leave} onPointerDown={leave}>
      <h1 className="sr">Conversation</h1>
      <div className="turns" role="log" aria-live="polite" aria-relevant="additions">
        {turns.map(({ question, answer }) => (
          <Turn key={question.id} question={question} answer={answer} docCount={docsInfo.total_files}
            sourceShown={answer?.id === selectedId && sourceOpen} onSelect={onSelect} onCite={onCite}>
            {/* without a column, the source goes under the answer it belongs to */}
            {answer && answer.id === (selectedId ?? last.id) && inlineSource}
          </Turn>
        ))}
      </div>
      {next.length > 0 && <AskNext items={next} onSend={onSend} busy={busy} />}
    </div>
  )
}
