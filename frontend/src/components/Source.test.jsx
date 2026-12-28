import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import Source from './Source.jsx'

const answer = {
  id: 'a1', role: 'bot', content: 'The bank is ICICI.', streaming: false,
  model_used: 'openai/gpt-oss-120b', latency_ms: 6100, attempts: 1,
  reflection_reason: 'passed_all_checks', confidence: 0.78, flagged: false,
  sources: [
    { filename: 'invoice.pdf', page: 1, text: 'Bank Details\nName ICICI', score: 0.03 },
    { filename: 'terms.docx', page: 7, text: 'Payment within 30 days', score: 0.01 },
  ],
}

describe('Source', () => {
  it('shows one passage with its file, page, match and the shared words marked', () => {
    render(<Source message={answer} />)
    expect(screen.getByRole('heading', { name: 'invoice.pdf' })).toBeInTheDocument()
    expect(screen.getByText('Page 1, Top match')).toBeInTheDocument()
    expect(screen.getByText('ICICI', { selector: 'mark' })).toBeInTheDocument()
    expect(screen.getByText(/^Yellow marks the words/)).toBeInTheDocument()
    expect(screen.queryByText(/Payment within/)).not.toBeInTheDocument()
  })

  it('goes to the next passage and stops at the last', () => {
    const onTurn = vi.fn()
    const { rerender } = render(<Source message={answer} onTurn={onTurn} />)
    expect(screen.getByRole('button', { name: 'Previous passage' })).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Next passage' }))
    expect(onTurn).toHaveBeenCalledWith(2)
    rerender(<Source message={answer} n={2} onTurn={onTurn} />)
    expect(screen.getByRole('heading', { name: 'terms.docx' })).toBeInTheDocument()
    expect(screen.getByText('None of the answer’s own words were found on this page.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next passage' }))
    expect(onTurn).toHaveBeenCalledTimes(1)
  })

  it('does not use yellow, or call it proof, when the answer failed a check', () => {
    const { container } = render(<Source message={{ ...answer, reflection_reason: 'low_overlap_max_attempts_reached' }} />)
    expect(container.querySelector('.psg')).toHaveClass('unproven')
    expect(screen.getByText(/They don’t prove the answer/)).toBeInTheDocument()
  })

  it('gives no rank to a passage that is the only one', () => {
    render(<Source message={{ ...answer, sources: answer.sources.slice(0, 1) }} />)
    expect(screen.getByText('Page 1')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next passage' })).not.toBeInTheDocument()
  })

  it('explains an empty column', () => {
    const { rerender } = render(<Source message={null} waiting />)
    expect(screen.getByText('The passages will appear here with the answer.')).toBeInTheDocument()
    rerender(<Source message={{ ...answer, sources: [], reflection_reason: 'explicit_not_found' }} />)
    expect(screen.getByText(/No passage supported an answer/)).toBeInTheDocument()
    rerender(<Source message={{ ...answer, sources: [] }} />)
    expect(screen.getByText(/This answer cites no source/)).toBeInTheDocument()
  })
})
