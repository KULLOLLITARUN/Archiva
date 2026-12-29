import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import Library from './Library.jsx'
import { docBadge, docStatus, isAccepted } from '../docs.js'
import * as api from '../api.js'

vi.mock('../api.js', () => ({ apiUpload: vi.fn(), apiDeleteFile: vi.fn() }))

const ready = { file_id: 'f1', filename: 'Plan.docx', chunk_count: 49, status: 'ready' }
const reading = { file_id: 'f2', filename: 'scan.pdf', chunk_count: 0, status: 'processing', progress: [2, 8] }
const queued = { file_id: 'f3', filename: 'scan2.pdf', chunk_count: 0, status: 'processing', progress: null }
const failed = { file_id: 'f4', filename: 'blurry.pdf', chunk_count: 0, status: 'failed', message: 'OCR found no readable text' }

function lib(files, props = {}) {
  const onDocsChanged = vi.fn(() => Promise.resolve())
  const toast = vi.fn()
  render(<Library docsInfo={{ files }} onDocsChanged={onDocsChanged} toast={toast} {...props} />)
  return { onDocsChanged, toast }
}

afterEach(() => vi.clearAllMocks())

describe('docs helpers', () => {
  it('describes each document state', () => {
    expect(docStatus(ready).text).toBe('49 passages')
    expect(docStatus({ ...ready, chunk_count: 1 }).text).toBe('1 passage')
    expect(docStatus(reading)).toMatchObject({ tone: 'busy', text: 'Reading page 3 of 8', progress: 0.25 })
    expect(docStatus(queued)).toMatchObject({ text: 'Queued for OCR', progress: null })
    expect(docStatus(failed)).toMatchObject({ tone: 'bad', text: 'OCR found no readable text' })
    expect(docStatus({ status: 'failed' }).text).toBe('Processing failed')
  })

  it('says how far a second, detailed reading is, and how it ended', () => {
    const pdf = reread => docStatus({ ...ready, filename: 'guide.pdf', reread })
    expect(pdf({ state: 'waiting', progress: null })).toEqual({ tone: 'ok', text: 'Ready. Detailed reading: queued', progress: null })
    expect(pdf({ state: 'reading', progress: null }).text).toBe('Ready. Detailed reading: starting')
    expect(pdf({ state: 'reading', progress: [10, 40] })).toEqual({ tone: 'ok', text: 'Ready. Detailed reading: 10\u00a0of\u00a040\u00a0pages', progress: 0.25 })
    expect(pdf({ state: 'done', progress: null }).text).toBe('49 passages, read in detail')
    expect(pdf({ state: 'failed', progress: null }).text).toBe('49 passages. Detailed reading failed')
    expect(pdf(null).text).toBe('49 passages')      // not set up: nothing is claimed
  })

  it('badges by extension, and scans in progress as OCR', () => {
    expect(docBadge(ready)).toEqual({ type: 'doc', label: 'DOC' })
    expect(docBadge({ filename: 'notes.md', status: 'ready' })).toEqual({ type: 'txt', label: 'MD' })
    expect(docBadge(reading)).toEqual({ type: 'ocr', label: 'OCR' })
    expect(docBadge({ filename: 'scan.pdf', status: 'ready', ocr: true })).toEqual({ type: 'ocr', label: 'OCR' })
  })

  it('accepts the types the backend parses', () => {
    for (const f of ['a.pdf', 'a.DOCX', 'a.txt', 'a.md', 'a.csv', 'a.html', 'a.htm']) expect(isAccepted(f)).toBe(true)
    expect(isAccepted('a.exe')).toBe(false)
  })
})

describe('Library', () => {
  it('lists documents with status and OCR progress', () => {
    lib([ready, reading, queued, failed])
    expect(screen.getByText('49 passages')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: 'OCR progress for scan.pdf' })).toHaveAttribute('aria-valuenow', '25')
    expect(screen.getByRole('progressbar', { name: 'OCR progress for scan2.pdf' })).not.toHaveAttribute('aria-valuenow')
    expect(screen.getByText('OCR found no readable text')).toBeInTheDocument()
    expect(screen.getByLabelText('Cancel and remove scan.pdf')).toBeInTheDocument()
  })

  it('shows a detailed reading in progress on a document that can already be used', () => {
    const onPick = vi.fn()
    lib([{ ...ready, filename: 'guide.pdf', reread: { state: 'reading', progress: [10, 40] } }], { onPick })
    expect(screen.getByRole('progressbar', { name: 'Detailed reading of guide.pdf' })).toHaveAttribute('aria-valuenow', '25')
    fireEvent.click(screen.getByRole('button', { name: 'guide.pdf' }))
    expect(onPick).toHaveBeenCalled()
    expect(screen.getByLabelText('Remove guide.pdf')).toBeInTheDocument()
    expect(screen.queryByText(/OCR/)).not.toBeInTheDocument()
  })

  it('keeps the status line in short windows when it says more than a count', () => {
    // styles.css hides .doc-s of ready rows there, except on .doc--tell.
    const row = (name, state) => ({ ...ready, file_id: name, filename: name, reread: state && { state, progress: null } })
    lib([row('a.pdf', 'failed'), row('b.pdf', 'reading'), row('c.pdf', 'waiting'), row('d.pdf', 'done'), row('e.pdf', null)])
    const told = [...document.querySelectorAll('.doc--tell .doc-n')].map(n => n.textContent)
    expect(told).toEqual(['a.pdf', 'b.pdf', 'c.pdf'])
  })

  it('picks a document that is ready, and only that', () => {
    const onPick = vi.fn()
    lib([ready, reading, failed], { onPick, pickedId: 'f1' })
    const row = screen.getByRole('button', { name: 'Plan.docx' })
    expect(row).toHaveAttribute('aria-current', 'true')
    fireEvent.click(row)
    expect(onPick).toHaveBeenCalledWith(ready)
    expect(screen.queryByRole('button', { name: 'scan.pdf' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'blurry.pdf' })).not.toBeInTheDocument()
  })

  it('shows the numbers the answer cites a document by, and which came from a scan', () => {
    lib([ready, { ...ready, file_id: 'f9', filename: 'fax.pdf', ocr: true }], { cited: { 'Plan.docx': [1, 3] } })
    expect(screen.getByText('1, 3')).toHaveTextContent('Cited as 1, 3')
    expect(screen.getByText('49 passages, from a scan')).toBeInTheDocument()
  })

  it('says so when the library is empty', () => {
    lib([])
    expect(screen.getByText(/No documents yet/)).toBeInTheDocument()
  })

  it('asks before removing, and can be told to keep the document', () => {
    lib([ready])
    fireEvent.click(screen.getByLabelText('Remove Plan.docx'))
    expect(screen.getByText('Remove from library?')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Keep' }))
    expect(api.apiDeleteFile).not.toHaveBeenCalled()
    expect(screen.getByText('49 passages')).toBeInTheDocument()
  })

  it('removes a document and refreshes the list', async () => {
    api.apiDeleteFile.mockResolvedValue({})
    const { onDocsChanged, toast } = lib([ready])
    fireEvent.click(screen.getByLabelText('Remove Plan.docx'))
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(onDocsChanged).toHaveBeenCalled())
    expect(api.apiDeleteFile).toHaveBeenCalledWith('f1')
    expect(toast).toHaveBeenCalledWith('Plan.docx removed', 'info')
  })

  it('uploads dropped files and rejects unsupported ones', async () => {
    api.apiUpload.mockResolvedValue({ status: 'ok', chunk_count: 12 })
    const { onDocsChanged, toast } = lib([])
    const good = new File(['x'], 'report.md')
    const bad = new File(['x'], 'tool.exe')
    fireEvent.drop(screen.getByRole('list', { name: 'Documents' }), { dataTransfer: { files: [good, bad], types: ['Files'] } })
    expect(toast).toHaveBeenCalledWith('tool.exe: unsupported type', 'err')
    await waitFor(() => expect(onDocsChanged).toHaveBeenCalled())
    expect(api.apiUpload).toHaveBeenCalledWith(good)
    expect(toast).toHaveBeenCalledWith('report.md: 12 passages indexed', 'ok')
  })
})
