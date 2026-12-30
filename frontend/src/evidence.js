/**
 * evidence.js — turns a finished /chat answer into what the page shows with
 * it: a verdict, the checks it passed, and the passages it cites.
 *
 * Only claims what the backend actually verified. Reflection
 * (agents/reflection.py) runs its checks in order and stops at the first
 * failure, and the response carries only the FINAL outcome:
 *   - "passed_all_checks": every check passed on the accepted attempt.
 *   - "<reason>_max_attempts_reached": the best answer still failed <reason>;
 *     checks after that one never ran, so they are not listed as passed.
 *   - "<reason>" alone: the answer failed <reason> and its retry crashed, so
 *     the rejected answer came back.
 *   - "decomposed_N_subquestions": multi-hop; each sub-answer was reflected
 *     on separately. "_unverified" is added when one came back without
 *     passing, and failure_type is set if any failed or wasn't found.
 * Only "passed_all_checks" is shown as passed. Any other reason, or none, is
 * not: a reason this file doesn't know must never turn into a green label.
 * An answer can also cover part of a question and say "Not found in the
 * document" for the rest, or say so in its own words ("The document does not
 * mention a penalty"). The checks then cover the answered part, and the
 * page says a part is missing instead of calling the answer grounded.
 * Why an earlier, rejected attempt failed is not reported, so the page
 * says a draft was rejected without naming a reason it doesn't know.
 *
 * A reopened conversation carries each turn's saved checks; turns saved
 * before checks were recorded arrive with `restored: true` and no checks,
 * and the page says so instead of defaulting to "passed".
 */

import { maskModel } from './brand.js'
import { TAG_RE } from './citations.js'
import { fileType } from './docs.js'

export { fileType }

const MAX_SUFFIX = '_max_attempts_reached'

const FAILED_CHECK = {
  ungrounded_numbers: 'A number in the answer is not in the source',
  ungrounded_numbers_strong_model_failed: 'A number in the answer is not in the source',
  wrong_year_table: 'A number comes from another year’s table',
  wrong_table_row: 'A number comes from another row of the table',
  low_overlap: 'Wording barely overlaps the passages',
  low_overlap_retry_model: 'Wording barely overlaps the passages',
  possible_contradiction: 'May contradict the source',
  answer_too_long: 'Answer longer than the check allows',
  answer_too_short: 'Answer too short to verify',
  judge_fail: 'A second check found a claim the passages don’t support',
  low_confidence: 'Confidence too low to accept',
}

const NOT_FOUND_REASONS = ['explicit_not_found', 'no_chunks_retrieved', 'no_results', 'answer_too_short_max_attempts']

/**
 * True when there is no answer to verify: the request failed, or the AI
 * provider was unreachable / rate-limited or its settings are wrong (agents/loop.py's
 * NO_ANSWER_REASONS come with a fixed message, never a generated answer).
 */
export function isFailedAnswer(m) {
  return Boolean(m.isError) || ['error', 'provider_unavailable', 'model_unavailable', 'api_key_problem'].includes(m.reflection_reason)
    || (m.content || '').trim().startsWith('Service temporarily unavailable')
}

const NOT_FOUND_RE = /not\s+found\s+in\s+the\s+documents?\b/i
const saysNotFound = m => NOT_FOUND_RE.test(m.content || '')

/** True when nothing was answered. The backend sends no sources with a
 *  refusal, so the phrase next to sources is an answer with a part missing. */
export function isNotFoundAnswer(m) {
  const reason = m.reflection_reason || ''
  return NOT_FOUND_REASONS.some(r => reason.startsWith(r)) || (saysNotFound(m) && !m.sources?.length)
}

// The same gap in the model's own words. It has to be the documents that lack
// something: "The contract does not include support" is a fact from them.
const DOCS = String.raw`(?:documents?|documentation|context|sources?|text|passages?|excerpts?)`
const THE_DOCS = String.raw`(?:the|these|this|your|any|any of the)\s+(?:[a-z]+\s+){0,2}?${DOCS}\b`
const NOT = String.raw`(?:do|does|did)(?:\s+not|n't)`
const COVERS = '(?:mention|contain|state|specify|include|provide|say|cover|give|list|address|indicate)'
const GAP_RE = new RegExp([
  String.raw`\b${THE_DOCS}\s+${NOT}\s+(?:[a-z]+ly\s+)?${COVERS}\b`,
  String.raw`\b${THE_DOCS}\s+(?:contains?|provides?|includes?|gives?|has|have|makes?)\s+no\s+(?:information|mention|details?|reference)\b`,
  String.raw`(?:\bnot|n't)\s+(?:[a-z]+ly\s+)?(?:mentioned|stated|specified|provided|covered|included|given|listed|available|addressed|found)\s+(?:any\w+\s+)?(?:in|by)\s+${THE_DOCS}`,
  String.raw`\bno\s+(?:information|mention|details?|reference)\b.*\b(?:in|by)\s+${THE_DOCS}`,
].join('|'), 'i')

const HEADING_RE = /^\s*\*\*.+\?\*\*\s*$/          // agents/loop.py's title over each sub-answer
const CLAUSE_RE = /\s*;\s*|,\s+|\s+(?:and|but|while|whereas|however|although|though)\s+/i
const STATES_RE = /\d|\b(?:is|are|was|were|has|have|will|must)\b/i
const YES_NO_RE = /^\W*(?:yes|no)\W*$/i

/** True when the answer covers part of the question and says the documents
 *  lack the rest. An answer that only says so has no answered part. */
function hasMissingPart(m) {
  if (saysNotFound(m)) return true
  const sentences = (m.content || '').split('\n').filter(line => !HEADING_RE.test(line)).join('\n')
    .replace(TAG_RE, ' ').replace(/[*_`]/g, '').replace(/’/g, "'")
    .split(/(?<=[.!?])\s+|\n+/)
  let gap = false
  let answered = false
  for (const s of sentences) {
    if (GAP_RE.test(s)) {
      gap = true
      // "It renews in March 2027, but the document does not mention a penalty."
      answered ||= s.split(CLAUSE_RE).some(c => !GAP_RE.test(c) && STATES_RE.test(c))
    } else if (/[\p{L}\p{N}]/u.test(s) && !YES_NO_RE.test(s)) {
      answered = true
    }
  }
  return gap && answered
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`
const seconds = ms => `${(ms / 1000).toFixed(1)} s`

/**
 * The backend's score is an unbounded fusion score, not a probability, so
 * relevance is shown relative to the best passage of the same answer: the
 * top passage gets 5 bars, the rest scale down from it (minimum 1).
 */
function relevanceBars(score, best) {
  if (!(best > 0) || !(score > 0)) return 1
  return Math.max(1, Math.min(5, Math.round((score / best) * 5)))
}
const REL_LABEL = ['', 'Weak match', 'Partial match', 'Good match', 'Strong match', 'Top match']

export function buildEvidence(m) {
  const attempts = m.attempts ?? 1
  const reason = m.reflection_reason || ''
  const { label: model } = maskModel(m.model_used)
  const sources = m.sources || []
  const files = new Set(sources.map(s => s.filename)).size
  const best = Math.max(0, ...sources.map(s => s.score || 0))
  const passages = sources.map((s, i) => {
    const rel = relevanceBars(s.score, best)
    return {
      n: i + 1,
      filename: s.filename || 'Unknown',
      page: s.page,
      fileId: s.file_id || null,   // not recorded for turns saved before pages could be opened
      type: fileType(s.filename),
      text: s.text || '',
      // Passages mark what was left out with their own "…". Conversations saved
      // before that hold a passage's first 200 characters, cut without a mark.
      truncated: (s.text || '').length === 200 && !s.text.endsWith('…'),
      rel,
      relLabel: REL_LABEL[rel],
    }
  })
  const modelCheck = { state: 'info', label: `Answered by ${model}`, meta: m.latency_ms ? seconds(m.latency_ms) : '' }

  if (isFailedAnswer(m)) {
    const unavailable = reason === 'provider_unavailable' || (m.content || '').trim().startsWith('Service temporarily unavailable')
    return {
      kind: 'error',
      title: 'No answer',
      note: unavailable
        ? 'The AI provider couldn’t be reached or its rate limit was hit, so nothing was generated or checked. Try again in a few minutes.'
        : reason === 'model_unavailable'
        ? 'The AI model Archiva is set to use isn’t available, so nothing was generated or checked. Trying again won’t help until the settings are corrected.'
        : reason === 'api_key_problem'
        ? 'The API key for the AI provider is missing or wasn’t accepted, so nothing was generated or checked. Trying again won’t help until it is corrected.'
        : (m.content || 'The request failed.'),
      confidence: null,
      checks: [],
      passages: [],
    }
  }

  if (isNotFoundAnswer(m)) {
    return {
      kind: 'notfound',
      title: 'Not in your documents',
      note: 'No passage supported an answer, so Archiva declined instead of guessing.',
      confidence: null,
      checks: [{ state: 'ok', label: 'Refused rather than guessed' }, ...(m.restored ? [] : [modelCheck])],
      passages: [],
    }
  }

  if (m.restored) {
    return {
      kind: 'unrecorded',
      title: 'Checks not recorded',
      note: 'This answer was saved before Archiva kept its verification results. Its cited passages are below.',
      confidence: null,
      checks: [],
      passages,
    }
  }

  const cites = files
    ? { state: 'ok', label: 'Cites its sources', meta: plural(files, 'doc') }
    : { state: 'warn', label: 'No source cited' }
  const retried = attempts > 1
    ? [{ state: 'warn', label: `Earlier ${attempts > 2 ? 'drafts' : 'draft'} rejected, retried`, meta: plural(attempts, 'attempt') }]
    : []
  const partial = hasMissingPart(m)
  const missing = partial ? [{ state: 'warn', label: 'Part of the question isn’t in your documents' }] : []
  const flagged = m.flagged ? [{ state: 'warn', label: 'Flagged by the output validator' }] : []
  const confidence = typeof m.confidence === 'number' ? m.confidence : null

  if (reason.endsWith(MAX_SUFFIX)) {
    const base = reason.slice(0, -MAX_SUFFIX.length)
    return {
      kind: 'unverified',
      title: 'Best effort, not fully verified',
      note: `After ${plural(attempts, 'attempt')} the best answer still failed a check. Read it against the passages.`,
      confidence,
      checks: [{ state: 'warn', label: FAILED_CHECK[base] || 'Failed a quality check' }, ...missing, cites, ...flagged, modelCheck],
      passages,
    }
  }

  const multi = reason.match(/^decomposed_(\d+)_subquestions(_unverified)?$/)
  if (multi) {
    // A part the documents don't cover sets RETRIEVAL_FAILURE, but failed no check.
    const noFailure = ['UNKNOWN', 'NONE', ...(partial ? ['RETRIEVAL_FAILURE'] : [])]
    const failed = multi[2] || (m.failure_type && !noFailure.includes(m.failure_type))
    return {
      kind: failed ? 'unverified' : partial ? 'partial' : 'grounded',
      title: failed ? 'Partly verified' : partial ? 'Partly answered' : 'Grounded answer',
      note: `Split into ${multi[1]} sub-questions, each checked against its own sources.`,
      confidence,
      checks: [
        failed ? { state: 'warn', label: 'A sub-answer failed a check' }
          : { state: 'ok', label: partial ? 'Every part that was answered passed its checks' : 'Every sub-answer passed its checks' },
        ...missing, cites, ...flagged, modelCheck,
      ],
      passages,
    }
  }

  if (reason !== 'passed_all_checks') {
    const reported = reason !== '' && reason !== 'not_reflected'
    return {
      kind: 'unverified',
      title: reported ? 'Best effort, not fully verified' : 'Not verified',
      note: reported
        ? 'This answer failed a check and no better one was produced. Read it against the passages.'
        : 'No check results were reported for this answer. Read it against the passages.',
      confidence: reported ? confidence : null,
      checks: [
        { state: 'warn', label: reported ? FAILED_CHECK[reason] || 'Failed a quality check' : 'Checks not reported' },
        ...missing, cites, ...flagged, modelCheck,
      ],
      passages,
    }
  }

  const passed = [
    cites,
    { state: 'ok', label: 'Numbers match the source' },
    { state: 'ok', label: 'No contradictions found' },
    { state: 'ok', label: 'Wording matches the passages' },
  ]
  if (partial) {
    return {
      kind: 'partial',
      title: 'Partly answered',
      note: 'Part of the question isn’t in your documents. The part that was answered passed every check.',
      confidence,
      checks: [...missing, ...retried, ...passed, ...flagged, modelCheck],
      passages,
    }
  }
  return {
    kind: retried.length ? 'healed' : 'grounded',
    title: retried.length ? 'Grounded after self-healing' : 'Grounded answer',
    note: retried.length
      ? 'A first draft failed a check, so Archiva retried before answering.'
      : 'Passed every check on the first attempt.',
    confidence,
    checks: [...retried, ...passed, ...flagged, modelCheck],
    passages,
  }
}

const TRY = ['', 'first', 'second', 'third']

/**
 * What stands beside an answer, from its evidence `ev`:
 *   notices: what the reader must know before trusting it, shown above it.
 *   passed:  one line on what it passed, or '' when a notice says otherwise.
 * An answer with no source, or one the output validator flagged, never gets a
 * plain "passed" line, even though its own checks passed.
 */
export function verdict(m, ev) {
  const attempts = m.attempts ?? 1
  const parts = (m.reflection_reason || '').match(/^decomposed_(\d+)/)?.[1]
  const firstWarning = ev.checks.find(c => c.state === 'warn')?.label
  const compare = 'Compare the answer with its passages.'

  if (ev.kind === 'unrecorded') {
    return { notices: [{ tone: 'note', title: ev.title, text: 'This answer was saved before Archiva kept its check results.' }], passed: '' }
  }

  const notices = []
  let passed = ''
  if (ev.kind === 'unverified') {
    const unreported = ev.title === 'Not verified'
    notices.push({
      tone: 'bad',
      title: unreported ? 'Not verified' : 'Not fully verified',
      text: unreported ? `No check results were reported. ${compare}`
        : `${firstWarning}${attempts > 1 && !parts ? `, even after ${attempts} tries` : ''}. ${compare}`,
    })
  } else if (ev.kind === 'partial') {
    notices.push({ tone: 'warn', title: 'Partly answered', text: 'Part of the question isn’t in your documents.' })
    passed = parts ? 'Every part that was answered passed its checks' : 'The part that was answered passed every check'
  } else {
    passed = parts ? `All ${parts} parts passed their checks`
      : `Passed every check${attempts > 1 ? ` on the ${TRY[attempts] || `${attempts}th`} try` : ''}`
  }
  if (m.flagged) notices.push({ tone: 'warn', title: 'Flagged by the output validator', text: compare })
  if (!ev.passages.length) notices.push({ tone: 'warn', title: 'No source cited', text: 'There is no passage to compare this answer with.' })
  return { notices, passed: m.flagged || !ev.passages.length ? '' : passed }
}

// ── Passage highlighting ──────────────────────────────────────────────────
// Approximate: the backend doesn't say which span supported which claim, so
// mark the passage words that also appear in the answer. Single words only
// count when they're distinctive (numbers, acronyms, long non-stopwords); common
// words only count as part of a run of two or more shared words.

const STOP = new Set(('the a an and or of to in on for is are was were be been by with as at from that this these those it its ' +
  'into than then there their they them which who whom what when where how why not no but if so such can could should would ' +
  'will may might must do does did has have had also each any all more most other some only same very just about over under ' +
  'source page document').split(' '))

const WORD_RE = /[\p{L}\p{N}][\p{L}\p{N}@._'-]*[\p{L}\p{N}]|[\p{L}\p{N}]/gu
// "U.S." is "US", but the point in a number counts: 2.5 is not 25.
const norm = w => w.toLowerCase().replace(/(?<!\d)\.|\.(?!\d)/g, '')
// Models write "Build-Clone-1" with look-alike hyphens, spaces and quotes, which
// the document doesn't. One character for one, so positions still fit the text.
const plain = t => t.replace(/[\u2010-\u2015\u2212]/g, '-').replace(/[\u00a0\u2002-\u200a\u202f\u3000]/g, ' ').replace(/\u2019/g, "'")

export function highlight(text, answer) {
  // File names in the citations aren't something the answer states.
  const answerWords = new Set((plain(answer.replace(TAG_RE, ' ')).match(WORD_RE) || []).map(norm))
  const tokens = [...plain(text).matchAll(WORD_RE)].map(t => ({ start: t.index, end: t.index + t[0].length, raw: t[0], w: norm(t[0]) }))
  const shared = tokens.map(t => answerWords.has(t.w))
  // Numbers, long words, and acronyms (ICICI, IFSC) are specific enough alone;
  // a lone digit ("1", a page or step number) is not.
  const distinctive = t => (/\d/.test(t.w) && t.w.length >= 2) || (t.w.length >= 6 && !STOP.has(t.w)) || /^[A-Z]{3,}$/.test(t.raw)

  // Group shared tokens into runs (adjacent tokens with only spaces/punctuation between).
  const marks = []
  let i = 0
  while (i < tokens.length) {
    if (!shared[i]) { i++; continue }
    let j = i
    while (j + 1 < tokens.length && shared[j + 1] && /^[\s,:;/·-]*$/.test(text.slice(tokens[j].end, tokens[j + 1].start))) j++
    const run = tokens.slice(i, j + 1)
    const content = run.filter(t => !STOP.has(t.w))
    if ((run.length >= 2 && content.length >= 1) || run.some(distinctive)) {
      marks.push([run[0].start, run[run.length - 1].end])
    }
    i = j + 1
  }

  const out = []
  let pos = 0
  for (const [s, e] of marks) {
    if (s > pos) out.push({ text: text.slice(pos, s), mark: false })
    out.push({ text: text.slice(s, e), mark: true })
    pos = e
  }
  if (pos < text.length) out.push({ text: text.slice(pos), mark: false })
  return out
}
