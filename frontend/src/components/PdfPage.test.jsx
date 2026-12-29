import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import Source from './Source.jsx'

const answer = {
  id: 'a1', role: 'bot', content: 'The bank is ICICI.', streaming: false, attempts: 1,
  reflection_reason: 'passed_all_checks', confidence: 0.78,
  sources: [{ filename: 'invoice.pdf', page: 2, text: 'Bank Details\nName ICICI', score: 0.03, file_id: 'f1' }],
}
const found = { page: 2, pages: 3, width: 600, height: 800, has_text: true, marks: [[0.1, 0.5, 0.2, 0.02]] }
let reply

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
  reply = () => ({ ok: true, json: async () => found })
  vi.stubGlobal('fetch', vi.fn(async () => reply()))
})
afterEach(() => { vi.unstubAllGlobals(); delete Element.prototype.scrollIntoView })

const open = (message = answer) => {
  render(<Source message={message} />)
  fireEvent.click(screen.getByRole('button', { name: 'Open the PDF page' }))
}

describe('PdfPage', () => {
  it('opens the cited page with the proof marked and in view', async () => {
    open()
    expect(await screen.findByText(/^Yellow marks the words/, { selector: '.dlg span' })).toBeInTheDocument()
    const [url, { body }] = fetch.mock.calls[0]
    expect(url).toBe('/files/f1/pages/2/marks')
    expect(JSON.parse(body).parts).toContainEqual({ text: 'ICICI', mark: true })
    expect(screen.getByRole('img', { name: 'Page 2 of invoice.pdf' })).toHaveAttribute('src', '/files/f1/pages/2')
    expect(document.querySelector('.pdfp i').style.top).toBe('50%')
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled()
  })

  it('marks nothing on a page the passage is not on', async () => {
    open()
    await screen.findByText('Page 2 of 3')
    reply = () => ({ ok: true, json: async () => ({ ...found, page: 3, marks: [] }) })
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }))
    expect(await screen.findByText(/The passage is on another page/)).toBeInTheDocument()
    expect(JSON.parse(fetch.mock.calls.at(-1)[1].body).parts).toEqual([])
    expect(screen.getByRole('button', { name: 'Next page' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('says why nothing is marked', async () => {
    reply = () => ({ ok: true, json: async () => ({ ...found, has_text: false, marks: [] }) })
    open()
    expect(await screen.findByText(/This page is a picture/)).toBeInTheDocument()
  })

  it('does not call it proof when the answer failed a check', async () => {
    open({ ...answer, reflection_reason: 'low_overlap_max_attempts_reached' })
    await waitFor(() => expect(document.querySelector('.pdfp')).toHaveClass('unproven'))
    expect(screen.getAllByText(/They don’t prove the answer/)).toHaveLength(2)
  })

  it('shows the reason when the page cannot be opened', async () => {
    reply = () => ({ ok: false, json: async () => ({ detail: 'This document is no longer in the library.' }) })
    open()
    expect(await screen.findByRole('alert')).toHaveTextContent('no longer in the library')
  })

  it('is offered only for a PDF whose document is known', () => {
    const { rerender } = render(<Source message={{ ...answer, sources: [{ ...answer.sources[0], file_id: null }] }} />)
    expect(screen.queryByRole('button', { name: 'Open the PDF page' })).not.toBeInTheDocument()
    rerender(<Source message={{ ...answer, sources: [{ ...answer.sources[0], filename: 'terms.docx' }] }} />)
    expect(screen.queryByRole('button', { name: 'Open the PDF page' })).not.toBeInTheDocument()
  })
})
