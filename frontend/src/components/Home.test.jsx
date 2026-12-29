import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import Home from './Home.jsx'

const doc = (id, filename, more = {}) => ({ file_id: id, filename, chunk_count: 3, status: 'ready', preview: `${filename} title\nFirst line of ${filename}.`, ...more })
const LEAVE = doc('f1', 'leave.txt'), VENDORS = doc('f2', 'vendors.pdf')
const library = files => ({ files, total_files: files.filter(f => f.status === 'ready').length, total_chunks: 9 })
const topics = [
  { label: 'Leave', prompts: ['How many days?', 'Who approves it?'], files: ['leave.txt', 'leave.txt'] },
  { label: 'Vendors', prompts: ['Who supplies Atlas?'], files: ['vendors.pdf'] },
]

function home(props = {}) {
  const onSend = vi.fn(), onAddDocs = vi.fn(), onAllDocs = vi.fn()
  const view = render(<Home topics={topics} topicsLoaded docsLoaded docsInfo={library([LEAVE, VENDORS])} busy={false}
    onSend={onSend} onAddDocs={onAddDocs} onAllDocs={onAllDocs} {...props} />)
  return { onSend, onAddDocs, onAllDocs, ...view, inFront: () => view.container.querySelector('figcaption b').textContent }
}

describe('Home', () => {
  it('asks a question from the documents, and names the document it is about', () => {
    const { onSend } = home()
    const question = screen.getByRole('button', { name: 'Who supplies Atlas? vendors.pdf' })
    fireEvent.click(question)
    expect(onSend).toHaveBeenCalledWith('Who supplies Atlas?')
  })

  it('brings a question’s document to the front of the stack, showing its real first lines', () => {
    const { container, inFront } = home()
    expect(inFront()).toBe('leave.txt')
    fireEvent.focus(screen.getByRole('button', { name: /Who supplies Atlas/ }))
    expect(inFront()).toBe('vendors.pdf')
    const front = [...container.querySelectorAll('.sheet')].find(s => s.style.getPropertyValue('--k') === '0')
    expect(front).toHaveTextContent('First line of vendors.pdf.')
  })

  it('shows only the chosen document’s questions, and the way back', () => {
    const { onAllDocs, inFront } = home({ doc: VENDORS })
    expect(screen.getByRole('heading', { name: 'Questions about vendors.pdf' })).toBeInTheDocument()
    expect(screen.queryByText('How many days?')).not.toBeInTheDocument()
    expect(inFront()).toBe('vendors.pdf')
    fireEvent.click(screen.getByRole('button', { name: 'Show all documents' }))
    expect(onAllDocs).toHaveBeenCalled()
  })

  it('says when a document has no suggested questions', () => {
    home({ topics: [topics[0]], doc: VENDORS })
    expect(screen.getByText(/No suggested questions for this document/)).toBeInTheDocument()
  })

  it('says questions are on the way instead of implying there are none', () => {
    home({ topics: [], topicsLoaded: false })
    expect(screen.getByRole('status')).toHaveTextContent('Finding questions in your documents…')
  })

  it('shows six questions first and the rest on request', () => {
    home({ topics: [{ label: 'T', prompts: Array.from({ length: 9 }, (_, i) => `Question ${i}?`) }] })
    expect(screen.getAllByRole('listitem')).toHaveLength(6)
    fireEvent.click(screen.getByRole('button', { name: 'Show all 9 questions' }))
    expect(screen.getAllByRole('listitem')).toHaveLength(9)
  })

  it('still works with a backend that sends no opening text and no file names', () => {
    const { container } = home({
      docsInfo: library([doc('f1', 'leave.txt', { preview: undefined })]),
      topics: [{ label: 'Leave', prompts: ['How many days?'] }],
    })
    expect(screen.getByLabelText('Ask your document')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'How many days?' })).toBeInTheDocument()
    expect(container.querySelector('.fname')).toHaveTextContent('leave.txt')
  })

  it('offers to add a document when the library is empty', () => {
    const { onAddDocs } = home({ docsInfo: library([]) })
    expect(screen.getByRole('heading', { name: 'Add your first document' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Add documents' }))
    expect(onAddDocs).toHaveBeenCalled()
    expect(screen.queryByText('Questions from your documents')).not.toBeInTheDocument()
  })

  it('does not call the library empty before it has loaded, or while a scan is being read', () => {
    const { unmount } = home({ docsInfo: library([]), docsLoaded: false })
    expect(screen.queryByText('Add your first document')).not.toBeInTheDocument()
    unmount()
    home({ docsInfo: library([doc('s1', 'scan.pdf', { status: 'processing' })]) })
    expect(screen.getByRole('heading', { name: 'Reading your documents' })).toBeInTheDocument()
  })
})
