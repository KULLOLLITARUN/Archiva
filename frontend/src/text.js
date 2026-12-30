/**
 * text.js: turns a document's extracted text into something readable on a page.
 */

/**
 * Join the lines a text file wrapped at a fixed width, and keep the real line
 * breaks. A line is taken as wrapped when it doesn't end a sentence and the next
 * one carries on in lower case, or when it is about as long as such files get.
 */
export function unwrap(text = '') {
  const lines = text.replace(/\r/g, '').split('\n')
  let out = lines[0]
  for (let i = 1; i < lines.length; i++) {
    const above = lines[i - 1], line = lines[i]
    const wrapped = above.trim() && line.trim() && !/[.:;!?]$/.test(above.trim())
      && (/^[a-z]/.test(line) || above.length >= 55)
    out += (wrapped ? ' ' : '\n') + line
  }
  return out.replace(/\n{2,}/g, '\n').trim()
}

const TITLE_MAX = 90   // a longer first line is already body text

/** A document's opening text as { title, paragraphs }, for the page the UI draws. */
export function pageOf(preview = '') {
  const lines = unwrap(preview).split('\n').map(l => l.trim()).filter(Boolean)
  const title = lines[0] && lines[0].length <= TITLE_MAX ? lines.shift() : ''
  return { title, paragraphs: lines }
}

export const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`

// ── Words, for comparing an answer with its passages ──────────────────────

export const STOP = new Set(('the a an and or of to in on for is are was were be been by with as at from that this these those it its ' +
  'into than then there their they them which who whom what when where how why not no but if so such can could should would ' +
  'will may might must do does did has have had also each any all more most other some only same very just about over under ' +
  'source page document').split(' '))

export const WORD_RE = /[\p{L}\p{N}][\p{L}\p{N}@._'-]*[\p{L}\p{N}]|[\p{L}\p{N}]/gu
// "U.S." is "US", but the point in a number counts: 2.5 is not 25.
export const norm = w => w.toLowerCase().replace(/(?<!\d)\.|\.(?!\d)/g, '')
// Models write "Build-Clone-1" with look-alike hyphens, spaces and quotes, which
// the document doesn't. One character for one, so positions still fit the text.
export const plain = t => t.replace(/[\u2010-\u2015\u2212]/g, '-').replace(/[\u00a0\u2002-\u200a\u202f\u3000]/g, ' ').replace(/\u2019/g, "'")
