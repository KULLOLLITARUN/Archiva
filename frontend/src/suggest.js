/**
 * suggest.js — the questions offered on the home page and, as "Ask next",
 * under the latest answer.
 *
 * Both come from the same pool: the /suggestions topics, questions the backend
 * generated from the documents. Nothing here claims a question is answerable.
 */

/**
 * The home page's questions as [{ prompt, file }]. `file` is the document the
 * backend's search matched, or null when it didn't say. All of them, taking one
 * document after the other so the first few aren't all about the same one; or
 * only the ones `filename` answers, even if another document is named first.
 */
export function starterQuestions(topics = [], filename = null) {
  const seen = new Set()
  const groups = new Map()
  const own = []      // the ones `filename` answers
  for (const t of topics) {
    (t.prompts || []).forEach((prompt, i) => {
      if (seen.has(prompt)) return
      seen.add(prompt)
      const file = t.files?.[i] || null
      const key = file || `topic ${t.label}`
      groups.set(key, [...(groups.get(key) || []), { prompt, file }])
      if (filename && (file === filename || t.also?.[i]?.includes(filename))) own.push({ prompt, file: filename })
    })
  }
  if (filename) return own
  const lists = [...groups.values()]
  const longest = Math.max(0, ...lists.map(l => l.length))
  return Array.from({ length: longest }, (_, i) => lists.flatMap(l => l[i] || [])).flat()
}

const STOP = new Set(('the a an and or of to in on for is are was were be been by with as at from that this these those it its ' +
  'into than then there their they them which who whom what when where how why not no but if so such can could should would ' +
  'will may might must do does did has have had also each any all more most other some only same very just about over under ' +
  'your you used use using source page document documents').split(' '))

const words = text => new Set(
  (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).filter(w => w.length > 2 && !STOP.has(w)),
)

// A question reduced to what tells it apart, so "In which city is the pallet
// wrapper?" and "...located?" count as one. Word order, numbers and the question
// word stay: "When was it signed?" and "Who signed it?" are different questions.
const FILLER = new Set(['the', 'a', 'an', 'is', 'are', 'in', 'at', 'located', 'situated'])
const norm = q => {
  const all = q.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []
  return all.filter(w => !FILLER.has(w)).map(w => (w === 'which' ? 'what' : w)).join(' ')
}

/**
 * "Ask next": up to `n` questions not yet asked in this conversation (in the
 * same or nearly the same words), the ones
 * sharing most words with the last question and answer first, and at most
 * `perTopic` from one topic so the list isn't three rewordings of one thing.
 */
export function nextQuestions(topics = [], messages = [], n = 3, perTopic = 2) {
  const asked = new Set(messages.filter(m => m.role === 'user').map(m => norm(m.content || '')))
  const lastQ = [...messages].reverse().find(m => m.role === 'user')?.content || ''
  const lastA = [...messages].reverse().find(m => m.role === 'bot')?.content || ''
  const context = words(`${lastQ} ${lastA}`)

  const pool = topics.flatMap((t, ti) => (t.prompts || []).map((prompt, pi) => ({ label: t.label, prompt, order: ti * 100 + pi })))
    .filter(c => !asked.has(norm(c.prompt)))
    .map(c => {
      let score = 0
      for (const w of words(`${c.label} ${c.prompt}`)) if (context.has(w)) score++
      return { ...c, score }
    })
    .sort((a, b) => b.score - a.score || a.order - b.order)

  const picked = []
  const used = {}
  for (const c of pool) {
    if ((used[c.label] || 0) >= perTopic) continue
    picked.push({ label: c.label, prompt: c.prompt })
    used[c.label] = (used[c.label] || 0) + 1
    if (picked.length === n) break
  }
  return picked
}
