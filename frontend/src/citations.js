/**
 * citations.js — turns the model's inline "[Source: file.pdf, page 1]" tags
 * into numbered citation buttons that point at the answer's passages.
 *
 * Passage n is sources[n - 1] (the order the Evidence panel lists them in).
 * A tag names a file and page, and several passages can share both (a text
 * file is all page 1). The backend doesn't say which one was meant, so the
 * citation shows the one that clearly has the claim's words, else all of them.
 */

import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { STOP, WORD_RE, norm, plain } from './text.js'

export const TAG_RE = /[ \t]*[[【]\s*Source:([^\]】]*)[\]】]/gi
const TAG_RE_NO_GROUP = /[[【]\s*Source:[^\]】]*[\]】]/gi   // split() would keep a group's text
// A citation still streaming in ("[Sou", "[Source: Azu") has no closing
// bracket yet and would flash on screen before being replaced.
const OPEN_TAG_TAIL_RE = /[ \t]*[[【]\s*([A-Za-z]{0,6}:?[^\]】]{0,200})$/

// Models swap in look-alike characters when they copy a file name
// (non-breaking hyphens, narrow spaces); same folding as main.py.
export function normalizeName(text = '') {
  return text.replace(/[‐-―−]/g, '-').replace(/[\s  ]+/g, ' ').trim().toLowerCase()
}

/** "a.pdf, page 1; b.docx | Page 2" → [{ file: 'a.pdf', page: 1 }, { file: 'b.docx', page: 2 }] */
export function parseTag(inner) {
  return inner.split(';').map(part => {
    const m = part.match(/^(.*?)(?:\s*[,|]\s*(?:page|pages|p\.|pp\.)\s*(\d+).*)?$/i)
    const file = normalizeName((m?.[1] || part).replace(/^\s*["']|["']\s*$/g, ''))
    return { file, page: m?.[2] ? Number(m[2]) : null }
  }).filter(c => c.file)
}

const wordsOf = text => new Set((plain(text).match(WORD_RE) || []).map(norm))

/**
 * Of the passages `nums`, the one the claim comes from, if its words settle it:
 * it has every number in the claim that any of them has, and either a number the
 * others lack or at least two more of the claim's words. Otherwise all of them:
 * a claim can draw on two passages, and a guess must not look like a fact.
 */
export function narrowToClaim(nums, claim, sources) {
  const texts = nums.map(n => sources[n - 1].text || '')
  // Old saved answers hold only a passage's first 200 characters.
  if (nums.length < 2 || texts.some(t => !t || (t.length === 200 && !t.endsWith('…')))) return nums
  const said = [...wordsOf(claim)].filter(w => /\d/.test(w) || (w.length > 2 && !STOP.has(w)))
  const has = texts.map(t => { const words = wordsOf(t); return said.filter(w => words.has(w)) })
  const figures = has.map(ws => ws.filter(w => /\d/.test(w)))
  const all = new Set(figures.flat()).size

  const best = has.reduce((b, ws, i) => (
    figures[i].length > figures[b].length || (figures[i].length === figures[b].length && ws.length > has[b].length) ? i : b), 0)
  const clear = figures[best].length === all && has.every((ws, i) => (
    i === best || figures[i].length < all || ws.length + 2 <= has[best].length))
  return clear ? [nums[best]] : nums
}

/** The text a tag at the end of `before` stands for: back to the previous tag or line. */
function claimBefore(before) {
  const line = before.slice(before.lastIndexOf('\n') + 1)
  return line.split(TAG_RE_NO_GROUP).filter(part => /[\p{L}\p{N}]/u.test(part)).at(-1) || ''
}

/**
 * Passage numbers (1-based) a tag refers to: same file and page, else same file;
 * narrowed by the `claim` it stands behind, if given.
 */
export function citedNumbers(inner, sources, claim = '') {
  const names = sources.map(s => normalizeName(s.filename))
  const out = new Set()
  for (const { file, page } of parseTag(inner)) {
    const sameFile = names.flatMap((n, i) => (n === file || n.includes(file) || file.includes(n) ? [i + 1] : []))
    const samePage = sameFile.filter(n => page == null || sources[n - 1].page === page)
    for (const n of narrowToClaim(samePage.length ? samePage : sameFile, claim, sources)) out.add(n)
  }
  return [...out].sort((a, b) => a - b)
}

// The model sometimes also writes the source out for people to read,
// "*Source:* plan.docx, Page 1 [Source: plan.docx | Page 1]", often as a
// bullet of its own. With the tag shown as a citation number, that text is
// a duplicate: drop the lead-in, then fold a line left holding only tags
// onto the line above, so the number sits at the end of the claim.
const LEAD_IN_RE = /(?<![[【]\s{0,3})(?:\*\*|\*|_)?Sources?:(?:\*\*|\*|_)?[^\n[【]*?(?=[[【]\s*Source:)/gi
const TAGS_ONLY_LINE_RE = /^\s*(?:[-*+]|\d+[.)])?\s*((?:[ \t]*[[【]\s*Source:[^\]】]*[\]】])+)\s*$/i

export function foldSourceLines(text) {
  const lines = text.replace(LEAD_IN_RE, '').split('\n')
  const out = []
  for (const line of lines) {
    const tagsOnly = line.match(TAGS_ONLY_LINE_RE)
    const prev = out.findLastIndex(l => l.trim())
    if (tagsOnly && prev >= 0) out[prev] = out[prev].replace(/\s+$/, '') + ' ' + tagsOnly[1].trim()
    else out.push(line)
  }
  return out.join('\n')
}

/** Removes a half-written tag at the end of a streaming answer. */
export function dropOpenTag(text) {
  const tail = text.match(OPEN_TAG_TAIL_RE)
  if (!tail) return text
  const inside = tail[1].toLowerCase()
  return 'source:'.startsWith(inside) || inside.startsWith('source:') ? text.slice(0, tail.index) : text
}

function citeButton(nums, answerId) {
  const label = `Source${nums.length > 1 ? 's' : ''} ${nums.join(', ')}`
  return `<button type="button" class="cite" data-a="${answerId}" data-ns="${nums.join(' ')}" aria-label="${label}">${nums.join(', ')}</button>`
}

// A number belongs to the word before it and must not start a line alone. (A
// no-break space isn't enough: browsers may still break beside a button.)
const CITED_WORD_RE = /[^\s<>]{0,24} <button type="button" class="cite"[^>]*>[\d, ]+<\/button>/g

// Models write look-alike spaces (no-break, narrow no-break, thin...) where a
// plain one belongs, e.g. "token t" for "token t". Browsers draw a narrow
// no-break space almost invisibly, so the words read as "tokent".
const ODD_SPACES_RE = /[      　]/g

/**
 * Sanitised HTML for an answer: markdown rendered, each source tag replaced
 * by a numbered citation. With no sources to point at, tags stay as text,
 * since then they're the only provenance shown. Repeating the same
 * citation back to back ("…[1] [1]") collapses to one.
 */
export function answerHtml(content = '', sources = [], { answerId = '', streaming = false } = {}) {
  let text = (streaming ? dropOpenTag(content) : content).replace(ODD_SPACES_RE, ' ')
  if (sources.length) {
    text = foldSourceLines(text)
    text = text.replace(TAG_RE, (_, inner, at, whole) => {
      const nums = citedNumbers(inner, sources, claimBefore(whole.slice(0, at)))
      return nums.length ? ` ${citeButton(nums, answerId)}` : ''
    })
    text = text.replace(/(<button type="button" class="cite"[^>]*>[\d, ]+<\/button>)(\s*\1)+/g, '$1')
  }
  text = text.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim()
  const html = marked.parse(text).replace(CITED_WORD_RE, '<span class="cite-end">$&</span>')
  return DOMPurify.sanitize(html, { ADD_ATTR: ['data-a', 'data-ns'] })
}
