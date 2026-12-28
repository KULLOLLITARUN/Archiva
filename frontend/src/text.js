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
