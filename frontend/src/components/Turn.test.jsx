import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import Turn from './Turn.jsx'

const question = { id: 'q1', role: 'user', content: 'What is the answer?' }

function answer(overrides = {}) {
  return {
    id: 'a1', role: 'bot', content: 'The answer is 42.',
    sources: [{ filename: 'facts.pdf', page: 3, text: 'The answer is 42.', score: 0.03 }],
    intent: 'qa', model_used: 'llama-3.1-8b-instant',
    latency_ms: 2400, flagged: false, streaming: false,
    attempts: 1, reflected: false,
    reflection_reason: 'passed_all_checks', confidence: 0.9,
    ...overrides,
  }
}
const turn = (overrides, props) => render(<Turn question={question} answer={answer(overrides)} docCount={4} {...props} />)

describe('Turn: the question', () => {
  it('is a heading, as plain text rather than markdown', () => {
    render(<Turn question={{ ...question, content: '**not bold**' }} />)
    expect(screen.getByRole('heading', { name: '**not bold**' })).toBeInTheDocument()
  })
})

describe('Turn: the answer', () => {
  it('renders markdown content as HTML', () => {
    const { container } = turn({ content: 'this is **bold** text' })
    expect(container.querySelector('.body strong')).toHaveTextContent('bold')
  })

  it('sanitizes injected script tags out of LLM-generated content', () => {
    const { container } = turn({ content: 'hello <script>window.pwned = true</script> world' })
    expect(container.querySelector('script')).toBeNull()
  })

  it('says it passed, and lists what was checked with confidence and time', () => {
    const { container } = turn()
    expect(screen.getByText('Passed every check')).toBeInTheDocument()
    expect(container.querySelector('.flag')).toBeNull()
    expect(screen.getByText('Numbers match the source')).toBeInTheDocument()
    expect(screen.getByText('Confidence, 90%')).toBeInTheDocument()
    expect(screen.getByText('Answered by Archiva Swift, 2.4 s')).toBeInTheDocument()
  })

  it('never renders the raw model id', () => {
    const { container } = turn()
    expect(container.textContent).not.toMatch(/llama|8b/i)
  })

  it('puts a warning above an answer that failed a check, and never says it passed', () => {
    const { container } = turn({ attempts: 3, reflection_reason: 'ungrounded_numbers_max_attempts_reached' })
    const flag = container.querySelector('.flag')
    expect(flag).toHaveTextContent('Not fully verified. A number in the answer is not in the source, even after 3 tries.')
    expect(flag.compareDocumentPosition(container.querySelector('.body')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(container.textContent).not.toMatch(/passed/i)
  })

  it('turns an inline source tag into a numbered citation', () => {
    const onCite = vi.fn()
    turn({ content: 'The answer is 42. [Source: facts.pdf, page 3]' }, { onCite })
    expect(screen.queryByText(/Source:/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Source 1' }))
    expect(onCite).toHaveBeenCalledWith('a1', [1])
  })

  it('offers its source only while another one is on screen', () => {
    const onSelect = vi.fn()
    const { unmount } = turn({}, { onSelect, sourceShown: true })
    expect(screen.queryByRole('button', { name: 'Show its source' })).not.toBeInTheDocument()
    unmount()
    turn({}, { onSelect })
    fireEvent.click(screen.getByRole('button', { name: 'Show its source' }))
    expect(onSelect).toHaveBeenCalledWith('a1')
  })

  it('shows a refusal without checks or a source to open', () => {
    const { container } = turn({
      content: 'Not found in the document.', reflection_reason: 'explicit_not_found', sources: [], confidence: 0,
    }, { onSelect: () => {} })
    expect(screen.getByText('Not in your documents.')).toBeInTheDocument()
    expect(screen.getByText(/none of your 4 documents/)).toBeInTheDocument()
    expect(container.querySelector('.checks')).toBeNull()
  })

  it('shows a failed request as no answer', () => {
    turn({ content: 'Something went wrong. Please try again.', isError: true, sources: [] })
    expect(screen.getByText('No answer.')).toBeInTheDocument()
  })

  it('says "No answer" once when the backend explains why', () => {
    const { container } = turn({
      content: 'No answer was generated: the API key is missing.', reflection_reason: 'api_key_problem', sources: [],
    })
    expect(container.querySelector('.body')).toHaveTextContent(/^No answer\. The API key is missing\.$/)
  })

  it('shows the answered part when another part is not in the documents', () => {
    const { container } = turn({ content: 'It renews in March. The fee is Not found in the document. [Source: facts.pdf, page 3]' })
    expect(screen.getByText(/It renews in March/)).toBeInTheDocument()
    expect(container.querySelector('.flag')).toHaveTextContent('Partly answered.')
    expect(screen.getByText('The part that was answered passed every check')).toBeInTheDocument()
  })

  it('says what is happening until the first token, then shows the answer without a verdict', () => {
    const { container, rerender } = turn({ content: '', streaming: true })
    expect(screen.getByRole('status')).toHaveTextContent('Searching your 4 documents…')
    rerender(<Turn question={question} answer={answer({ content: 'The ans', streaming: true })} docCount={4} />)
    expect(container.querySelector('.body')).toHaveTextContent('The ans')
    expect(container.querySelector('.checks')).toBeNull()
  })
})
