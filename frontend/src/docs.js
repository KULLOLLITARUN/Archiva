/**
 * docs.js — what the UI knows about a document from /docs-loaded:
 * which files can be uploaded, the type badge to show, and its status line.
 */

// Mirrors SUPPORTED_EXTENSIONS in ingestion/parser.py.
export const ACCEPTED_EXTENSIONS = ['.pdf', '.docx', '.txt', '.md', '.csv', '.html', '.htm']
export const ACCEPT_ATTR = ACCEPTED_EXTENSIONS.join(',')

export function extensionOf(filename = '') {
  const i = filename.lastIndexOf('.')
  return i < 0 ? '' : filename.slice(i).toLowerCase()
}

export function isAccepted(filename) {
  return ACCEPTED_EXTENSIONS.includes(extensionOf(filename))
}

/** Colour family for the type badge: pdf | doc | ocr | txt (see .ft-* in styles.css). */
export function fileType(filename = '') {
  const ext = extensionOf(filename)
  if (ext === '.pdf') return 'pdf'
  if (ext === '.docx' || ext === '.doc') return 'doc'
  return 'txt'
}

/**
 * Badge for a library row. Only scans go through background OCR, so a
 * processing or failed document is a scan, and /docs-loaded marks an
 * indexed one with `ocr`. (Scans indexed before that flag existed show
 * as PDF; nothing recorded how they were read.)
 */
export function docBadge(f) {
  if (f.ocr || f.status === 'processing' || f.status === 'failed') return { type: 'ocr', label: 'OCR' }
  const ext = extensionOf(f.filename)
  const label = { '.pdf': 'PDF', '.docx': 'DOC', '.doc': 'DOC', '.md': 'MD', '.csv': 'CSV', '.html': 'HTML', '.htm': 'HTML' }[ext] || 'TXT'
  return { type: fileType(f.filename), label }
}

/**
 * A PDF can be asked about at once and is then read again, more slowly, to get
 * its tables right. /docs-loaded reports that as `reread` ({ state, progress }),
 * null when it isn't set up on the server or the file was never queued for it.
 */
export function isBeingReadAgain(f) {
  return f.status === 'ready' && ['waiting', 'reading'].includes(f.reread?.state)
}

/**
 * The document on its way into the library, for the page stack on Home, or
 * null: { name, state: 'reading' | 'sending' | 'queued', page, text, count }.
 * The one whose pages are being read goes first, then one being uploaded, as
 * those are where something happens. `sending` holds the names being uploaded;
 * nobody knows how far those are, so there is no page number for them.
 */
export function incomingDoc(files = [], sending = []) {
  const scans = files.filter(f => f.status === 'processing')
  const count = scans.length + sending.length
  const reading = scans.find(f => f.progress?.[1])
  if (reading) {
    const [done, total] = reading.progress
    return { name: reading.filename, state: 'reading', page: Math.min(done + 1, total), text: docStatus(reading).text, count }
  }
  if (sending.length) return { name: sending[0], state: 'sending', page: 0, text: 'Uploading…', count }
  if (scans.length) return { name: scans[0].filename, state: 'queued', page: 0, text: docStatus(scans[0]).text, count }
  return null
}

/**
 * Status line and progress (0..1, or null when unknown) for a library row.
 * progress is [pages_done, pages_total] while a file is read, null while queued.
 */
export function docStatus(f) {
  if (f.status === 'processing') {
    const [done, total] = f.progress || []
    return total
      ? { tone: 'busy', text: `Reading page ${Math.min(done + 1, total)} of ${total}`, progress: done / total }
      : { tone: 'busy', text: 'Queued for OCR', progress: null }
  }
  if (f.status === 'failed') return { tone: 'bad', text: f.message || 'Processing failed' }
  const again = f.reread?.state
  if (isBeingReadAgain(f)) {
    const [done, total] = f.reread.progress || []
    // No-break spaces: in the narrow column the count goes to the next line whole.
    const text = again === 'waiting' ? 'Ready. Detailed reading: queued'
      : total ? `Ready. Detailed reading: ${`${done} of ${total} pages`.replaceAll(' ', '\u00a0')}` : 'Ready. Detailed reading: starting'
    return { tone: 'ok', text, progress: total ? done / total : null }
  }
  const n = f.chunk_count ?? 0
  const how = again === 'done' ? ', read in detail' : again === 'failed' ? '. Detailed reading failed' : ''
  return { tone: 'ok', text: `${n.toLocaleString()} passage${n === 1 ? '' : 's'}${how}` }
}
