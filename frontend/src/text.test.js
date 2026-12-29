import { describe, expect, it } from 'vitest'
import { pageOf, plural, unwrap } from './text.js'

describe('unwrap', () => {
  it('joins lines a text file wrapped, and keeps real line breaks', () => {
    const file = 'Leave Policy\nAll full-time employees accrue 20 days of paid vacation per year, credited\nat the start of each year.\nSick leave is separate.'
    expect(unwrap(file)).toBe('Leave Policy\nAll full-time employees accrue 20 days of paid vacation per year, credited at the start of each year.\nSick leave is separate.')
  })

  it('leaves short lines of a list or an address alone', () => {
    expect(unwrap('Name: Ada\r\nCity: Pune\r\n\r\nPhone: 5')).toBe('Name: Ada\nCity: Pune\nPhone: 5')
  })
})

describe('pageOf', () => {
  it('takes a short first line as the title', () => {
    expect(pageOf('Leave Policy\n\nTwenty days a year.')).toEqual({ title: 'Leave Policy', paragraphs: ['Twenty days a year.'] })
  })

  it('has no title when the text starts straight away, and copes with no text', () => {
    const long = 'word '.repeat(40).trim()
    expect(pageOf(long)).toEqual({ title: '', paragraphs: [long] })
    expect(pageOf(undefined)).toEqual({ title: '', paragraphs: [] })
  })
})

it('plural counts with a separator', () => {
  expect(plural(1, 'passage')).toBe('1 passage')
  expect(plural(1048, 'passage')).toBe('1,048 passages')
})
