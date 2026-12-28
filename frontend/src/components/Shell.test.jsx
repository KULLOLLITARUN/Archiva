import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import TopBar from './TopBar.jsx'
import Sidebar from './Sidebar.jsx'
import { apiHealth } from '../api.js'

vi.mock('../api.js', () => ({ apiHealth: vi.fn(() => Promise.resolve({})) }))

const docsInfo = { files: [], total_files: 2, total_chunks: 1048 }

function topBar(props = {}) {
  return render(
    <TopBar summary="1 question, all 2 documents" backendStatus="" hasMessages={false} sourceOpen={false}
      onMenu={() => {}} onToggleSource={() => {}} onExport={() => {}} {...props} />
  )
}

describe('TopBar', () => {
  it('does not say "Offline" once the server it was waiting for has answered', async () => {
    // start.bat opens the page and the server together, so the page is often first.
    apiHealth.mockRejectedValueOnce(new Error('not up yet'))
    const bar = status => (
      <TopBar summary="" backendStatus={status} hasMessages={false} sourceOpen={false}
        onMenu={() => {}} onToggleSource={() => {}} onExport={() => {}} />
    )
    const { rerender } = render(bar('Connecting…'))
    await act(async () => {})
    expect(screen.getByRole('status')).toHaveTextContent('Connecting…')
    apiHealth.mockReset()
    apiHealth.mockResolvedValue({})
    rerender(bar(''))
    await act(async () => {})
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
  })

  it('hides export and the source toggle before the first message', () => {
    topBar()
    expect(screen.queryByLabelText('Export conversation')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show source' })).not.toBeInTheDocument()
  })

  it('shows or hides the source column', () => {
    const onToggleSource = vi.fn()
    topBar({ hasMessages: true, sourceOpen: true, onToggleSource })
    const toggle = screen.getByRole('button', { name: 'Hide source' })
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(toggle)
    expect(onToggleSource).toHaveBeenCalled()
  })

  it('exports as Markdown or PDF from the export menu', () => {
    const onExport = vi.fn()
    topBar({ hasMessages: true, onExport })
    fireEvent.click(screen.getByLabelText('Export conversation'))
    fireEvent.click(screen.getByRole('menuitem', { name: /PDF/ }))
    expect(onExport).toHaveBeenCalledWith('pdf')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('mentions the connection only when something is wrong with it', () => {
    const { unmount } = topBar()
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
    unmount()
    topBar({ backendStatus: 'Connecting…' })
    expect(screen.getByRole('status')).toHaveTextContent('Connecting…')
  })
})

describe('Sidebar', () => {
  it('counts the documents and switches theme', () => {
    const onTheme = vi.fn()
    render(<Sidebar docsInfo={docsInfo} theme="paper" onTheme={onTheme} />)
    expect(screen.getByRole('heading', { name: 'Documents 2' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Light' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Dark' }))
    expect(onTheme).toHaveBeenCalledWith('ink')
  })

  it('says how many documents are ready while a scan is still being read', () => {
    const scan = { file_id: 's', filename: 'scan.pdf', status: 'processing', progress: [1, 4] }
    render(<Sidebar docsInfo={{ files: [scan], total_files: 0, total_chunks: 0 }} theme="paper" onTheme={() => {}} />)
    expect(screen.getByText('0 of 1 ready')).toBeInTheDocument()
  })
})
