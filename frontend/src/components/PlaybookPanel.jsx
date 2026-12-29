/**
 * PlaybookPanel.jsx — how to use Archiva, opened from "Playbook" in the
 * library column.
 *
 * Describes the UI as it is, and claims nothing the app doesn't do: what each
 * check means is the same wording evidence.js uses.
 */

import { ChevronDown } from 'lucide-react'
import Modal from './Modal.jsx'
import { BRAND } from '../brand.js'

const STEPS = [
  {
    title: 'Add documents',
    body: <>Click <b>Add documents</b> in the library on the left, or drop files onto it. On a phone, open
      the menu first. PDF, Word (.docx), text, Markdown, CSV and HTML are ready within moments; scanned
      PDFs are read with OCR in the background, and their row shows the page it&rsquo;s on. Where detailed reading is set up, other PDFs are then read once
      more to get their tables right; you can ask about them meanwhile.</>,
  },
  {
    title: 'Ask a question',
    body: <>Type it in plain words and send it<span className="pb-kbd"> with <kbd>Enter</kbd>{' '}
      (<kbd>Shift</kbd> + <kbd>Enter</kbd> for a new line)</span>. Not sure where to start? The home page lists
      questions made from your documents. Click a document in the library to see only the ones about it.</>,
  },
  {
    title: 'Read the answer',
    body: <>The numbers <span className="num" aria-hidden="true">1</span> mark where each statement
      came from. Click one to see that passage. A line with the answer says how it was checked:</>,
    legend: true,
  },
  {
    title: 'Compare it with the source',
    body: <>The page beside the answer (under it on a phone) shows the passage it was taken from, with the
      words they share in yellow. Use the arrows to go through the others. In the library, each document the
      answer cites carries the same number. <b>What was checked</b> lists every check, with the confidence
      and the time it took.</>,
  },
  {
    title: 'Keep going',
    body: <>Follow-up questions are read in the context of the conversation, and <b>Ask next</b> under the latest
      answer offers more questions from your documents. <b>New conversation</b>{' '}
      <span className="pb-kbd">(or <kbd>N</kbd>) </span>starts fresh, <b>Conversations</b> opens an earlier one,
      and <b>Export</b> saves this one as Markdown or PDF.</>,
  },
]

const LABELS = [
  ['Passed every check', 'If it says “on the second try”, a first draft failed a check and was redone before you saw it.'],
  ['Partly answered', 'Part of the question isn’t in your documents. The part that was answered passed every check.'],
  ['Not fully verified', 'The best answer still failed a check after retrying. The line says which one, and the shared words turn grey.'],
]

const FAQ = [
  {
    q: 'Why does it say "Not in your documents"?',
    a: `No passage supported an answer, so ${BRAND.name} declined instead of guessing. Try the words your document uses, or add a document that covers the question.`,
  },
  {
    q: 'What are the checks?',
    a: 'Every number in the answer must appear in its passages, the answer must not contradict them, and its wording must overlap them. An answer that fails is retried with a different search or a stricter prompt.',
  },
  {
    q: 'What does the confidence score mean?',
    a: 'How much of the answer’s wording appears in the passages it used, less a little for each retry. It is listed under “What was checked”.',
  },
  {
    q: 'How do I remove a document?',
    a: 'Click the × on its row in the library (it appears when you point at the row; touch screens always show it), then confirm. Removing a scan that is still being read stops its OCR.',
  },
  {
    q: 'What is in Stats & maintenance?',
    a: 'What is indexed, how questions went since the server started (attempts, response time, confidence), and the share of all answers the output validator didn’t flag. Its Maintenance tab re-indexes files placed in the server’s test_docs/ folder, or removes every document.',
  },
  {
    q: 'Is there a dark theme?',
    a: 'Switch between Light and Dark at the bottom of the library. Until you pick one, it follows your system setting.',
  },
]

export default function PlaybookPanel({ onClose }) {
  return (
    <Modal title="Playbook" sub={`How to get answers you can check from ${BRAND.name}`} onClose={onClose}>
      <div>
        <p className="pb-lede">
          {BRAND.name} answers only from the documents in your library. Each answer is checked against
          the passages it came from before you see it, and when your documents don&rsquo;t cover a
          question, it says so instead of guessing.
        </p>

        <ol className="pb-steps">
          {STEPS.map(s => (
            <li className="pb-step" key={s.title}>
              <h3>{s.title}</h3>
              <p>{s.body}</p>
              {s.legend && (
                <dl className="pb-legend">
                  {LABELS.map(([label, text]) => <div key={label}><dt>{label}</dt><dd>{text}</dd></div>)}
                </dl>
              )}
            </li>
          ))}
        </ol>

        <h3 className="pb-h">Common questions</h3>
        <div className="pb-faq">
          {FAQ.map(item => (
            <details key={item.q}>
              <summary>{item.q}<ChevronDown size={18} strokeWidth={1.8} className="ico" aria-hidden="true" /></summary>
              <p>{item.a}</p>
            </details>
          ))}
        </div>

        <section className="pb-kb">
          <h3 className="pb-h">Keyboard</h3>
          <dl className="pb-keys">
            <div><dt><kbd>Enter</kbd></dt><dd>Send</dd></div>
            <div><dt><kbd>Shift</kbd> + <kbd>Enter</kbd></dt><dd>New line</dd></div>
            <div><dt><kbd>N</kbd></dt><dd>New conversation</dd></div>
            <div><dt><kbd>Esc</kbd></dt><dd>Close a panel</dd></div>
          </dl>
        </section>
      </div>
    </Modal>
  )
}
