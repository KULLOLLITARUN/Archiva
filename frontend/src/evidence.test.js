import { describe, expect, it } from 'vitest'
import { buildEvidence, fileType, highlight, verdict } from './evidence.js'

const base = {
  id: 'a1', role: 'bot', content: 'The invoice lists ICICI as the bank and ifox@icici as the UPI ID.',
  model_used: 'openai/gpt-oss-20b', latency_ms: 2400, attempts: 1, reflected: false,
  reflection_reason: 'passed_all_checks', confidence: 0.92, flagged: false,
  sources: [
    { filename: 'invoice.pdf', page: 1, text: 'Bank Details · Name ICICI · UPI ID ifox@icici', score: 0.03 },
    { filename: 'invoice.pdf', page: 1, text: 'Total Amount After Tax 4,490.00', score: 0.012 },
  ],
}
const labels = ev => ev.checks.map(c => `${c.state}:${c.label}`)

describe('buildEvidence', () => {
  it('reports a first-try answer as grounded with every check passed', () => {
    const ev = buildEvidence(base)
    expect(ev.kind).toBe('grounded')
    expect(ev.confidence).toBe(0.92)
    expect(labels(ev)).toEqual([
      'ok:Cites its sources', 'ok:Numbers match the source', 'ok:No contradictions found',
      'ok:Wording matches the passages', 'info:Answered by Archiva Swift',
    ])
    expect(ev.checks[0].meta).toBe('1 doc')
    expect(ev.checks.at(-1).meta).toBe('2.4 s')
  })

  it('marks an answer accepted after a retry as self-healed, without inventing why', () => {
    const ev = buildEvidence({ ...base, attempts: 2, reflected: true })
    expect(ev.kind).toBe('healed')
    expect(ev.checks[0]).toMatchObject({ state: 'warn', label: 'Earlier draft rejected, retried', meta: '2 attempts' })
  })

  it('does not claim later checks passed when the best answer still failed one', () => {
    const ev = buildEvidence({ ...base, attempts: 3, reflection_reason: 'ungrounded_numbers_strong_model_failed_max_attempts_reached', confidence: 0 })
    expect(ev.kind).toBe('unverified')
    expect(labels(ev)).toContain('warn:A number in the answer is not in the source')
    expect(labels(ev)).not.toContain('ok:No contradictions found')
    expect(labels(ev)).not.toContain('ok:Numbers match the source')
  })

  it.each([
    ['ungrounded_numbers', 'A number in the answer is not in the source'],
    ['wrong_year_table', 'A number comes from another year’s table'],
    ['wrong_table_row', 'A number comes from another row of the table'],
    ['possible_contradiction', 'May contradict the source'],
    ['judge_fail', 'A second check found a claim the passages don’t support'],
    ['low_confidence', 'Confidence too low to accept'],
    ['a_reason_added_later', 'Failed a quality check'],
  ])('does not call a rejected answer grounded when its retry crashed (%s)', (reason, label) => {
    for (const attempts of [1, 2]) {
      const ev = buildEvidence({ ...base, attempts, reflection_reason: reason, confidence: 0 })
      expect(ev.kind).toBe('unverified')
      expect(ev.note).not.toMatch(/passed/i)
      expect(labels(ev)).toEqual([`warn:${label}`, 'ok:Cites its sources', 'info:Answered by Archiva Swift'])
    }
  })

  it.each(['not_reflected', undefined])('does not claim checks nobody reported (%s)', reason => {
    const ev = buildEvidence({ ...base, reflection_reason: reason, confidence: 1 })
    expect(ev.kind).toBe('unverified')
    expect(ev.confidence).toBeNull()
    expect(labels(ev)[0]).toBe('warn:Checks not reported')
    expect(labels(ev)).not.toContain('ok:Numbers match the source')
  })

  it('shows a refusal with no ring and no passages', () => {
    const ev = buildEvidence({ ...base, content: 'Not found in the document.', reflection_reason: 'explicit_not_found', confidence: 0, sources: [] })
    expect(ev.kind).toBe('notfound')
    expect(ev.confidence).toBeNull()
    expect(ev.passages).toEqual([])
  })

  describe('an answer with a part missing', () => {
    const partial = { ...base, content: `${base.content} The IFSC code is Not found in the document.` }

    it('is shown as partly answered, not as a refusal or as grounded', () => {
      const ev = buildEvidence(partial)
      expect(ev.kind).toBe('partial')
      expect(ev.passages).toHaveLength(2)
      expect(labels(ev)[0]).toBe('warn:Part of the question isn’t in your documents')
      expect(labels(ev)).toContain('ok:Numbers match the source')
    })

    it('keeps the answered parts of a multi-part question', () => {
      const content = '**Which bank?**\nICICI.\n\n**What is the IFSC code?**\nNot found in the document.'
      const split = { ...base, content, reflection_reason: 'decomposed_2_subquestions', failure_type: 'RETRIEVAL_FAILURE' }
      const ev = buildEvidence(split)
      expect(ev.kind).toBe('partial')   // refusing the missing part is not a failed check
      expect(ev.passages).toHaveLength(2)
      expect(labels(ev)).toContain('warn:Part of the question isn’t in your documents')
      expect(labels(ev)).toContain('ok:Every part that was answered passed its checks')
      expect(buildEvidence({ ...split, failure_type: 'UNKNOWN' }).kind).toBe('partial')

      for (const failed of [{ failure_type: 'HALLUCINATION' }, { reflection_reason: 'decomposed_2_subquestions_unverified' }]) {
        const bad = buildEvidence({ ...split, ...failed })
        expect(bad.kind).toBe('unverified')
        expect(labels(bad)).toContain('warn:A sub-answer failed a check')
      }
    })

    // The first two are from a live run, and were labelled "Grounded answer".
    it.each([
      'The Northwind Systems contract renews on **15 March 2027**.  \nThe document does not provide any information about an early termination penalty.  \n\n[Source: vendor_contracts.txt, page 1]',
      'Employees accrue **20 days of paid vacation per year**.  \nStock‑option information is not provided in the available documents.  \n\n[Source: hr_policy.txt, page 1]',
      'It renews on 15 March 2027, but the provided context doesn’t mention a penalty. [Source: vendor_contracts.txt, page 1]',
      'The account manager is Priya Raman. There is no information about a late fee in the documents.',
      '**When does it renew?**\n15 March 2027.\n\n**What is the penalty?**\nThe document contains no mention of a penalty.',
    ])('recognises a missing part in the model’s own words: %s', content => {
      const ev = buildEvidence({ ...base, content })
      expect(ev.kind).toBe('partial')
      expect(labels(ev)[0]).toBe('warn:Part of the question isn’t in your documents')
      // With no sources it must stay an answer: a refusal replaces its text.
      expect(buildEvidence({ ...base, content, sources: [] }).kind).toBe('partial')
    })

    it.each([
      ['a fact about something else', 'The contract does not include support, and refunds are not provided in cash.'],
      ['a "no" answer', 'No. The Specialized VM method does **not** run Sysprep; it never modifies the source VM. [Source: vm_cloning_runbook.txt, page 1]'],
      ['an event that did not happen', 'If an alert isn’t acknowledged within 15 minutes, it escalates to the secondary on‑call engineer.'],
      ['a missing answer with nothing else', 'No. The document does not mention stock options. [Source: hr_policy.txt, page 1]'],
      ['only missing answers', '**What is the fee?**\nThe document does not state a fee.\n\n**Who is the CEO?**\nThe CEO is not mentioned in the document.'],
    ])('does not claim a part is missing for %s', (_, content) => {
      expect(buildEvidence({ ...base, content }).kind).not.toBe('partial')
    })

    it('is still a refusal when no part was answered', () => {
      const content = '**Which bank?**\nNot found in the document.\n\n**Which branch?**\nNot found in the document.'
      expect(buildEvidence({ ...base, content, reflection_reason: 'decomposed_2_subquestions', failure_type: 'RETRIEVAL_FAILURE', sources: [] }).kind).toBe('notfound')
    })

    it('does not claim the answered part passed when it failed a check', () => {
      const ev = buildEvidence({ ...partial, attempts: 3, reflection_reason: 'possible_contradiction_max_attempts_reached' })
      expect(ev.kind).toBe('unverified')
      expect(labels(ev)).toContain('warn:Part of the question isn’t in your documents')
    })
  })

  it('flags an answer the output validator flagged', () => {
    expect(labels(buildEvidence({ ...base, flagged: true }))).toContain('warn:Flagged by the output validator')
  })

  it('reports multi-hop answers by sub-question outcome', () => {
    const ok = buildEvidence({ ...base, reflection_reason: 'decomposed_2_subquestions', failure_type: 'UNKNOWN' })
    expect(ok.kind).toBe('grounded')
    expect(ok.note).toMatch(/2 sub-questions/)
    const bad = buildEvidence({ ...base, reflection_reason: 'decomposed_2_subquestions', failure_type: 'HALLUCINATION' })
    expect(bad.kind).toBe('unverified')
    // Below the confidence floor there is no failure_type, only the suffix.
    const unsure = buildEvidence({ ...base, reflection_reason: 'decomposed_2_subquestions_unverified', failure_type: 'UNKNOWN' })
    expect(unsure.kind).toBe('unverified')
  })

  it('numbers passages and ranks relevance against the best one', () => {
    const [a, b] = buildEvidence(base).passages
    expect([a.n, b.n]).toEqual([1, 2])
    expect(a.rel).toBe(5)
    expect(a.relLabel).toBe('Top match')
    expect(b.rel).toBe(2)
  })

  it('warns when an answer cites nothing', () => {
    expect(labels(buildEvidence({ ...base, sources: [] }))[0]).toBe('warn:No source cited')
  })
})

describe('fileType', () => {
  it('maps extensions to badge types', () => {
    expect(fileType('a.PDF')).toBe('pdf')
    expect(fileType('plan.docx')).toBe('doc')
    expect(fileType('notes.md')).toBe('txt')
  })
})

describe('passage text', () => {
  const passage = text => buildEvidence({ ...base, sources: [{ filename: 'a.pdf', page: 1, text, score: 1 }] }).passages[0]

  it('is shown as sent: the API marks what it left out', () => {
    expect(passage(`… ${'word '.repeat(80)}…`).truncated).toBe(false)
    expect(passage('A short section, shown whole.').truncated).toBe(false)
  })

  it('still ends in "…" for conversations saved as the first 200 characters', () => {
    expect(passage('x'.repeat(200)).truncated).toBe(true)
  })
})

describe('verdict', () => {
  const answer = (over = {}) => ({
    content: 'It is 20 days.', attempts: 1, reflection_reason: 'passed_all_checks', confidence: 0.9,
    sources: [{ filename: 'a.txt', page: 1, text: 'It is 20 days.', score: 1 }], ...over,
  })
  const of = over => { const m = answer(over); return verdict(m, buildEvidence(m)) }
  const titles = over => of(over).notices.map(n => n.title)

  it('says how an answer passed, and warns of nothing', () => {
    expect(of()).toEqual({ notices: [], passed: 'Passed every check' })
    expect(of({ attempts: 2 }).passed).toBe('Passed every check on the second try')
    expect(of({ reflection_reason: 'decomposed_3_subquestions' }).passed).toBe('All 3 parts passed their checks')
  })

  it('never says "passed" about an answer that did not', () => {
    for (const reflection_reason of ['low_overlap_max_attempts_reached', 'judge_fail', 'decomposed_2_subquestions_unverified', 'a_reason_nobody_knows', '', 'not_reflected']) {
      expect(of({ reflection_reason }).passed).toBe('')
      expect(of({ reflection_reason }).notices[0].tone).toBe('bad')
    }
    expect(of({ reflection_reason: '' }).notices[0].text).toContain('No check results were reported')
  })

  it('does not present a flagged answer, or one with no source, as clean', () => {
    expect(of({ flagged: true }).passed).toBe('')
    expect(titles({ flagged: true })).toEqual(['Flagged by the output validator'])
    expect(of({ sources: [] }).passed).toBe('')
    expect(titles({ sources: [] })).toEqual(['No source cited'])
  })

  it('says when part of the question is missing, and only the answered part passed', () => {
    const partly = of({ content: 'It renews in March. The document does not mention a penalty.' })
    expect(partly.notices.map(n => n.title)).toEqual(['Partly answered'])
    expect(partly.passed).toBe('The part that was answered passed every check')
  })

  it('claims nothing about an answer saved before checks were recorded', () => {
    expect(of({ restored: true })).toMatchObject({ passed: '', notices: [{ tone: 'note', title: 'Checks not recorded' }] })
  })
})

describe('highlight', () => {
  const marked = (text, answer) => highlight(text, answer).filter(s => s.mark).map(s => s.text)

  it('marks distinctive words and numbers the answer shares with the passage', () => {
    expect(marked('Name ICICI · Branch Surat · UPI ID ifox@icici', base.content)).toEqual(['ICICI', 'UPI ID ifox@icici'])
    expect(marked('Total Amount After Tax 4,490.00', 'The total is 4,490.00.')).toEqual(['4,490.00'])
  })

  it('does not take 2.5 for 25, but still matches U.S. with US', () => {
    expect(marked('Rate 2.5%', 'The limit is $25.')).toEqual([])
    expect(marked('Limit 25', 'The rate is 2.5%.')).toEqual([])
    expect(marked('Rate 2.5%', 'The rate is 2.5%.')).toEqual(['Rate 2.5'])
    expect(marked('Ask the U.S. team', 'It is the US team.')).toEqual(['the U.S'])
  })

  it('marks runs of shared words but not lone common words', () => {
    expect(marked('Take a snapshot of the OS disk first', 'Take a snapshot of the OS disk.')).toEqual(['Take a snapshot of the OS disk'])
    expect(marked('the bank is open', 'the answer')).toEqual([])
    expect(marked('Zone 1 only', 'Use step 1.')).toEqual([])
  })

  it('keeps the full text when nothing matches', () => {
    expect(highlight('nothing here', 'unrelated')).toEqual([{ text: 'nothing here', mark: false }])
  })

  it('marks ids and names the answer writes with look-alike characters', () => {
    // Non-breaking hyphens and a narrow no-break space, as models write them.
    expect(marked('VM name: Build-Clone-1 in the portal', 'It is called **Build\u2011Clone\u20111**.')).toEqual(['Build-Clone-1'])
    expect(marked('Bill to Northgate Engineering today', 'The customer is Northgate\u202fEngineering.')).toEqual(['Northgate Engineering'])
    // The passage keeps its own characters.
    expect(highlight('from 2024\u20132026 on', 'It ran 2024-2026.').map(p => p.text).join('')).toBe('from 2024\u20132026 on')
  })

  it('marks a name with a slash in it as one piece', () => {
    expect(marked('Billed to M/S Northgate on Friday', 'The customer is M/S Northgate.')).toEqual(['M/S Northgate'])
  })

  it('does not mark words that only the cited file name contains', () => {
    expect(marked('Engineering handbook, second edition', 'It is 5 days. [Source: engineering_handbook.pdf, page 2]')).toEqual([])
    expect(marked('Engineering handbook, second edition', 'It is 5 days. [Source: Engineering handbook.pdf, page 2]')).toEqual([])
  })
})
