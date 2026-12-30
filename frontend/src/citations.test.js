import { describe, expect, it } from 'vitest'
import { answerHtml, citedNumbers, dropOpenTag, parseTag } from './citations.js'

const sources = [
  { filename: 'Azure_VM_Cloning_Plan.docx', page: 1 },
  { filename: 'Azure_VM_Cloning_Plan.docx', page: 2 },
  { filename: 'A4-S1-GST-Invoice.pdf', page: 1 },
]
const cites = html => [...new DOMParser().parseFromString(html, 'text/html').querySelectorAll('.cite')]
  .map(b => ({ n: b.textContent, ns: b.dataset.ns }))

describe('parseTag', () => {
  it('reads file and page, and several files separated by semicolons', () => {
    expect(parseTag(' a.pdf, page 3')).toEqual([{ file: 'a.pdf', page: 3 }])
    expect(parseTag(' a.pdf, page 1; b.docx, pages 2-3')).toEqual([{ file: 'a.pdf', page: 1 }, { file: 'b.docx', page: 2 }])
    expect(parseTag(' notes.md')).toEqual([{ file: 'notes.md', page: null }])
  })
})

describe('citedNumbers', () => {
  it('matches file and page', () => {
    expect(citedNumbers(' Azure_VM_Cloning_Plan.docx, page 2', sources)).toEqual([2])
  })

  it('falls back to every passage from the file when the page is unknown', () => {
    expect(citedNumbers(' Azure_VM_Cloning_Plan.docx', sources)).toEqual([1, 2])
    expect(citedNumbers(' Azure_VM_Cloning_Plan.docx, page 9', sources)).toEqual([1, 2])
  })

  it('tolerates the look-alike hyphens models copy into file names', () => {
    expect(citedNumbers(' A4‑S1‑GST‑Invoice.pdf, page 1', sources)).toEqual([3])
  })

  it('returns nothing for a file that is not among the sources', () => {
    expect(citedNumbers(' other.pdf, page 1', sources)).toEqual([])
  })
})

describe('answerHtml', () => {
  it('replaces tags with numbered citations, including the full-width variant', () => {
    const html = answerHtml('Snapshot first. [Source: Azure_VM_Cloning_Plan.docx, page 1] Pay by UPI.【Source: A4-S1-GST-Invoice.pdf, page 1】',
      sources, { answerId: 'a1' })
    expect(html).not.toContain('Source:')
    expect(cites(html)).toEqual([{ n: '1', ns: '1' }, { n: '3', ns: '3' }])
  })

  it('collapses the same citation repeated back to back', () => {
    const html = answerHtml('Step one. [Source: A4-S1-GST-Invoice.pdf, page 1] [Source: A4-S1-GST-Invoice.pdf, page 1]', sources)
    expect(cites(html)).toHaveLength(1)
  })

  it('drops a tag that points at no listed source', () => {
    expect(cites(answerHtml('Claim. [Source: other.pdf, page 1]', sources))).toEqual([])
  })

  it('keeps tags as text when there are no sources, since then they are the only provenance', () => {
    expect(answerHtml('Claim. [Source: a.pdf, page 1]', [])).toContain('[Source: a.pdf, page 1]')
  })

  it('leaves ordinary brackets and links alone', () => {
    const html = answerHtml('See [the docs](https://example.com) and [note].', sources)
    expect(html).toContain('href="https://example.com"')
    expect(html).toContain('[note]')
  })

  it('hides a half-written tag while streaming, but not an unrelated bracket', () => {
    expect(answerHtml('Snapshot first. [Sou', sources, { streaming: true })).not.toContain('[Sou')
    expect(dropOpenTag('Use option [A')).toBe('Use option [A')
  })
})

it('displays a tab, vertical tab and line break, which ran marked 18.0.1 out of memory', () => {
  expect(answerHtml('Before.\n\t\x0b\nAfter.')).toContain('After.')
})

describe('several passages from one page', () => {
  const one = [
    { filename: 'terms.txt', page: 1, text: 'Either party may end the agreement by giving 45 days written notice.' },
    { filename: 'terms.txt', page: 1, text: 'Late deliveries are charged at 3 percent of the order value, up to 90 days.' },
    { filename: 'terms.txt', page: 1, text: 'The contract manager is reachable on weekdays between 7 am and 11 am.' },
  ]
  const tag = '[Source: terms.txt, page 1]'
  const shown = (text, sources = one) => cites(answerHtml(text, sources)).map(c => c.n)

  it('numbers each claim by the passage that has its words and numbers', () => {
    expect(shown(`The notice period is 45 days. ${tag} Late deliveries cost 3 percent of the order. ${tag}`)).toEqual(['1', '2'])
    expect(shown(`- Notice: 45 days ${tag}\n- The contract manager is reachable on weekdays ${tag}`)).toEqual(['1', '3'])
  })

  it('shows every candidate when the words do not settle it', () => {
    expect(shown(`It is written down. ${tag}`)).toEqual(['1, 2, 3'])
    // One citation for two facts from two passages.
    expect(shown(`Notice is 45 days. Late deliveries cost 3 percent. ${tag}`)).toEqual(['1, 2, 3'])
  })

  it('names and opens all of them, and still collapses a repeat', () => {
    const html = answerHtml(`It is written down. ${tag} ${tag}`, one)
    expect(cites(html)).toEqual([{ n: '1, 2, 3', ns: '1 2 3' }])
    expect(html).toContain('aria-label="Sources 1, 2, 3"')
    expect(html).toContain('<span class="cite-end">down. <button')
  })

  it('does not decide from old passages that were cut short', () => {
    const cut = [one[0], { ...one[1], text: one[1].text.padEnd(200, ' and more') .slice(0, 200) }]
    expect(shown(`The notice period is 45 days. ${tag}`, cut)).toEqual(['1, 2'])
  })

  it('leaves other files out of it', () => {
    const mixed = [...one, { filename: 'fees.pdf', page: 1, text: 'The fee is 45 euros.' }]
    expect(shown(`The fee is 45 euros. [Source: fees.pdf, page 1]`, mixed)).toEqual(['4'])
  })
})

describe('model-written source lines', () => {
  // Shape copied from a real answer: a bullet that only restates the
  // source, then the machine tag with a "|" separator and look-alike characters.
  const real = [
    '1. **Phase 0 – Safety snapshot**',
    '   * Create a safety snapshot of that OS disk.',
    '   * *Source:* Azure_VM_Cloning_Plan.docx, Page 1【Source: Azure_VM_Cloning_Plan.docx | Page 2】',
    '2. **Phase 1 – Clone 1**',
  ].join('\n')

  it('reads the "|" page separator', () => {
    expect(parseTag(' Azure_VM_Cloning_Plan.docx | Page 2')).toEqual([{ file: 'azure_vm_cloning_plan.docx', page: 2 }])
  })

  it('drops the restated source and moves its citation onto the claim above', () => {
    const doc = new DOMParser().parseFromString(answerHtml(real, sources, { answerId: 'a1' }), 'text/html')
    expect(doc.body.textContent).not.toMatch(/Source:/)
    const item = [...doc.querySelectorAll('li')].find(li => li.textContent.includes('safety snapshot of that OS disk'))
    expect(item.querySelector('.cite').dataset.ns).toBe('2')
    expect(doc.querySelectorAll('li').length).toBe(3)   // the source-only bullet is gone
  })

  it('removes an inline lead-in before a tag but keeps the sentence', () => {
    const html = answerHtml('Pay by UPI. Source: A4-S1-GST-Invoice.pdf, page 1 [Source: A4-S1-GST-Invoice.pdf, page 1]', sources)
    expect(new DOMParser().parseFromString(html, 'text/html').body.textContent).toContain('Pay by UPI.')
    expect(html).not.toMatch(/Source:/)
    expect(cites(html)).toEqual([{ n: '3', ns: '3' }])
  })
})

describe('answerHtml line breaks', () => {
  const glued = text => {
    const doc = new DOMParser().parseFromString(answerHtml(text, sources), 'text/html')
    return [...doc.querySelectorAll('.cite-end')].map(e => e.textContent)
  }

  it('keeps a citation on the line of the word before it', () => {
    expect(glued('Pay by UPI. [Source: A4-S1-GST-Invoice.pdf, page 1]')).toEqual(['UPI. 3'])
  })

  it('also after bold text, without breaking the markup', () => {
    const text = 'Pay by **UPI**. [Source: A4-S1-GST-Invoice.pdf, page 1]'
    expect(glued(text)).toEqual(['. 3'])
    expect(answerHtml(text, sources)).toContain('<strong>UPI</strong><span class="cite-end">')
  })
})

describe('answerHtml look-alike spaces', () => {
  it('draws a narrow no-break space between words as a normal space', () => {
    // Seen live: "the hidden state for token t" rendered as "tokent".
    const html = answerHtml('The hidden state for token t is built from token t-1.', [])
    expect(html).toContain('token t is built from token t-1')
    expect(html).not.toMatch(/[  ]/)
  })

  it('still matches a citation whose file name has look-alike characters', () => {
    const sources = [{ filename: 'A4-S1-Invoice.pdf', page: 1, text: 't', score: 1 }]
    const html = answerHtml('Total is 5. [Source: A4‑S1‑Invoice.pdf, page 1]', sources, { answerId: 'a1' })
    expect(html).toContain('class="cite"')
  })
})
