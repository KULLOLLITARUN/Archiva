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

  it('offers to get questions for a picked document that has none', () => {
    const onGetQuestions = vi.fn()
    home({ topics: [topics[0]], doc: VENDORS, onGetQuestions })
    fireEvent.click(screen.getByRole('button', { name: 'Get questions' }))
    expect(onGetQuestions).toHaveBeenCalledWith('f2')
  })

  it('offers more when the picked document has some', () => {
    home({ doc: VENDORS })
    expect(screen.getByRole('button', { name: 'Get more questions' })).toBeInTheDocument()
  })

  it('shows no button when no document is picked among several', () => {
    home()
    expect(screen.queryByRole('button', { name: /Get .*questions/ })).not.toBeInTheDocument()
  })

  it('offers the button for the only document without it being picked', () => {
    home({ topics: [], docsInfo: library([VENDORS]) })
    expect(screen.getByRole('button', { name: 'Get questions' })).toBeInTheDocument()
  })

  it('says it is working, with the button off', () => {
    home({ topics: [], doc: VENDORS, asking: { f2: { busy: true } } })
    expect(screen.getByRole('status')).toHaveTextContent('Finding questions in vendors.pdf…')
    expect(screen.getByRole('button', { name: 'Get questions' })).toBeDisabled()
  })

  it('shows why it failed, and offers to try again', () => {
    home({ topics: [], doc: VENDORS, asking: { f2: { error: 'The AI service could not be reached.' } } })
    expect(screen.getByRole('alert')).toHaveTextContent('The AI service could not be reached.')
    expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled()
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
    expect(screen.getByRole('heading', { name: 'Reading your document' })).toBeInTheDocument()
  })

  describe('a document on its way in', () => {
    const scan = more => doc('s1', 'scan.pdf', { status: 'processing', chunk_count: 0, ...more })
    const caption = view => view.container.querySelector('figcaption').textContent
    const front = view => [...view.container.querySelectorAll('.sheet:not(.turned)')].find(s => s.style.getPropertyValue('--k') === '0')
    const again = (view, props) => view.rerender(<Home topics={topics} topicsLoaded docsLoaded busy={false} onSend={() => {}} {...props} />)

    it('lands on the stack while it is uploaded, even in an empty library', () => {
      const view = home({ docsInfo: library([]), sending: ['new.docx'] })
      expect(screen.getByRole('heading', { name: 'Reading your document' })).toBeInTheDocument()
      expect(caption(view)).toBe('new.docxUploading…')
      expect(front(view)).toHaveClass('incoming', 'is-sending')
    })

    it('shows the page the server is on, and turns it when that changes', () => {
      const view = home({ docsInfo: library([scan({ progress: null })]) })
      expect(caption(view)).toBe('scan.pdfQueued for OCR')
      again(view, { docsInfo: library([scan({ progress: [0, 3] })]) })
      expect(caption(view)).toBe('scan.pdfReading page 1 of 3')
      expect(view.container.querySelector('.turned')).toBeNull()      // no page has been read yet
      again(view, { docsInfo: library([scan({ progress: [1, 3] })]) })
      expect(caption(view)).toBe('scan.pdfReading page 2 of 3')
      expect(view.container.querySelector('.turned')).not.toBeNull()
    })

    it('leaves the other documents to ask about, and stays in front once it is ready', () => {
      const view = home({ docsInfo: library([LEAVE, scan({ progress: [0, 3] })]) })
      expect(screen.getByLabelText('Ask your document')).toBeInTheDocument()
      expect(screen.getByText(/is still being read/)).toHaveTextContent('“scan.pdf” is still being read. You can already ask about the rest.')
      again(view, { docsInfo: library([LEAVE, doc('s1', 'scan.pdf')]) })
      expect(caption(view)).toBe('scan.pdf3 passages')
      expect(screen.queryByText(/is still being read/)).not.toBeInTheDocument()
    })

    it('makes room for the document a question is about, and comes back', () => {
      const view = home({ docsInfo: library([LEAVE, VENDORS, scan({ progress: [0, 3] })]) })
      fireEvent.focus(screen.getByRole('button', { name: /Who supplies Atlas/ }))
      expect(caption(view)).toBe('vendors.pdf3 passages')
      fireEvent.pointerLeave(view.container.querySelector('.qs'))
      expect(caption(view)).toBe('scan.pdfReading page 1 of 3')
    })

    it('keeps moving while a ready PDF is read in detail, and stops when that ends', () => {
      const pdf = (state, progress) => ({ docsInfo: library([doc('p1', 'book.pdf', { chunk_count: 855, reread: { state, progress },
        reading_page: progress && { page: progress[0], text: `Text of page ${progress[0]}.` } })]) })
      const view = home(pdf('reading', [40, 200]))
      expect(caption(view).replace(/\u00a0/g, ' ')).toBe('book.pdfDetailed reading: 40 of 200 pages')
      expect(front(view).querySelector('.light')).not.toBeNull()
      expect(front(view)).toHaveTextContent('book.pdf, page 40Text of page 40.')      // not the first page all along
      expect(view.container.querySelector('.turned')).toBeNull()
      again(view, pdf('reading', [41, 200]))
      expect(front(view)).toHaveTextContent('Text of page 41.')
      expect(view.container.querySelector('.turned')).toHaveTextContent('Text of page 40.')
      again(view, pdf('done', null))
      expect(view.container.querySelector('.turned, .light')).toBeNull()
      expect(front(view)).toHaveTextContent('First line of book.pdf.')
      expect(caption(view)).toBe('book.pdf855 passages')
    })

    it('shows a long document as a stack, and a one-passage one as a page', () => {
      const sheets = n => { const v = home({ docsInfo: library([doc('p1', 'a.pdf', { chunk_count: n })]) }); const c = v.container.querySelectorAll('.sheet').length; v.unmount(); return c }
      expect([sheets(855), sheets(2), sheets(1)]).toEqual([5, 2, 1])
    })

    it('stays, greyed, with the reason when it is the only one and can’t be read', () => {
      const view = home({ docsInfo: library([scan({ status: 'failed', message: 'OCR found no readable text' })]) })
      expect(caption(view)).toBe('scan.pdfOCR found no readable text')
      expect(front(view)).toHaveClass('is-failed')
    })
  })
})
