import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from './App.jsx'
import * as api from './api.js'

vi.mock('./api.js', () => ({
  waitForBackend: vi.fn(() => Promise.resolve(true)),
  apiHealth: vi.fn(() => Promise.resolve({})),
  apiGetFiles: vi.fn(), apiGetSuggestions: vi.fn(), streamChat: vi.fn(),
  apiGetConversation: vi.fn(), apiListConversations: vi.fn(), apiExportConversation: vi.fn(),
  apiUpload: vi.fn(), apiDeleteFile: vi.fn(), apiDeleteConversation: vi.fn(),
}))

const file = (id, filename) => ({ file_id: id, filename, chunk_count: 2, status: 'ready', preview: filename })
const files = [file('f1', 'leave.txt'), file('f2', 'vendors.txt'), file('f3', 'roadmap.txt')]
const sources = [
  { filename: 'leave.txt', page: 1, text: 'Twenty days of leave.', score: 1 },
  { filename: 'vendors.txt', page: 2, text: 'Atlas is supplied by Northwind.', score: 0.5 },
]
const done = {
  done: true, sources, intent: 'qa', model_used: 'x', latency_ms: 1200, attempts: 1, reflection_reason: 'passed_all_checks', confidence: 1,
}

/** Phones ask matchMedia for the narrow layout; jsdom has no matchMedia of its own. */
const screenWidth = narrow => vi.stubGlobal('matchMedia', q => ({ matches: narrow && q.includes('max-width'), addEventListener() {}, removeEventListener() {} }))

async function ask(text = 'How many days?') {
  const box = await screen.findByRole('textbox')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
  fireEvent.change(box, { target: { value: text } })
  fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
  const { onToken, onDone } = api.streamChat.mock.lastCall[0]
  return () => act(() => {
    onToken('Twenty days [Source: leave.txt, page 1] from Northwind [Source: vendors.txt, page 2].')
    onDone(done)
  })
}

describe('App', () => {
  beforeEach(() => {
    screenWidth(false)
    api.apiGetFiles.mockResolvedValue({ files, total_files: 3, total_chunks: 6 })
    api.apiGetSuggestions.mockResolvedValue({ topics: [{ label: 'V', prompts: ['Who supplies Atlas?'], files: ['vendors.txt'] }] })
  })
  afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks() })

  it('shows the source beside the answer, and follows its citations', async () => {
    render(<App />)
    const finish = await ask()
    expect(screen.getByText('Searching your 3 documents…')).toBeInTheDocument()
    expect(screen.getByText('The passages will appear here with the answer.')).toBeInTheDocument()
    finish()
    expect(screen.getByRole('heading', { name: 'leave.txt' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Source 2' }))
    expect(screen.getByRole('heading', { name: 'vendors.txt' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Previous passage' }))
    expect(screen.getByRole('heading', { name: 'leave.txt' })).toBeInTheDocument()
  })

  it('follows a detailed reading until it is finished, then stops asking', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const guide = reread => ({ files: [{ ...file('f1', 'guide.pdf'), reread }], total_files: 1, total_chunks: 2 })
      api.apiGetFiles.mockResolvedValueOnce(guide({ state: 'reading', progress: [1, 4] }))
        .mockResolvedValue(guide({ state: 'done', progress: null }))
      render(<App />)
      expect(await screen.findByText('Ready. Detailed reading: 1 of 4 pages')).toBeInTheDocument()
      await act(() => vi.advanceTimersByTimeAsync(3100))
      expect(screen.getByText('2 passages, read in detail')).toBeInTheDocument()
      const asked = api.apiGetFiles.mock.calls.length
      await act(() => vi.advanceTimersByTimeAsync(9000))
      expect(api.apiGetFiles.mock.calls.length).toBe(asked)
    } finally { vi.useRealTimers() }
  })

  it('keeps a question typed while the answer is on its way, without sending it', async () => {
    render(<App />)
    const finish = await ask()
    const box = screen.getByLabelText('Ask a follow-up question')
    fireEvent.change(box, { target: { value: 'And sick leave?' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(api.streamChat).toHaveBeenCalledTimes(1)
    finish()
    expect(box).toHaveValue('And sick leave?')
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(api.streamChat).toHaveBeenCalledTimes(2)
  })

  it.each([
    [{ unreachable: true }, /server isn’t answering/],
    [{ unreachable: false }, /Something went wrong/],
    [{ unreachable: false, cutOff: true }, /answer was cut off/],
    [{ unreachable: true, cutOff: true }, /server isn’t answering/],
  ])('says whether the server is there when a question fails: %o', async (info, text) => {
    render(<App />)
    const box = await screen.findByRole('textbox')
    fireEvent.change(box, { target: { value: 'How much leave?' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    act(() => api.streamChat.mock.lastCall[0].onToken('Twenty da'))
    act(() => api.streamChat.mock.lastCall[0].onError('HTTP 500', info))
    expect(screen.getByText(text)).toBeInTheDocument()
    expect(screen.queryByText(/Twenty da/)).not.toBeInTheDocument()   // half an answer is not an answer
    const next = screen.getByLabelText('Ask a follow-up question')
    fireEvent.change(next, { target: { value: 'Again?' } })
    fireEvent.keyDown(next, { key: 'Enter' })
    expect(screen.getByRole('heading', { name: 'Again?' })).toBeInTheDocument()
  })

  describe('an answer to a conversation that was left', () => {
    const newConversation = () => fireEvent.click(screen.getByRole('button', { name: 'New conversation' }))
    const lateEndings = [
      ['finishes', ({ onToken, onDone }) => { onToken('Old answer.'); onDone({ ...done, sources: [] }) }],
      ['fails', ({ onError }) => onError('HTTP 500', { unreachable: false, cutOff: true })],
    ]

    it.each(lateEndings)('leaves the new answer and its source alone when it %s', async (_, end) => {
      render(<App />)
      await ask('Old question?')
      const old = api.streamChat.mock.lastCall[0]
      newConversation()
      const finish = await ask('New question?')
      finish()
      expect(screen.getByRole('heading', { name: 'leave.txt' })).toBeInTheDocument()
      act(() => end(old))
      expect(screen.getByRole('heading', { name: 'leave.txt' })).toBeInTheDocument()
      expect(screen.queryByText('Old answer.')).not.toBeInTheDocument()
    })

    it.each(lateEndings)('leaves the new question waiting when it %s', async (_, end) => {
      render(<App />)
      await ask('Old question?')
      const old = api.streamChat.mock.lastCall[0]
      newConversation()
      const finish = await ask('New question?')
      act(() => end(old))
      expect(screen.getByText('Searching your 3 documents…')).toBeInTheDocument()
      expect(screen.getByText('The passages will appear here with the answer.')).toBeInTheDocument()
      const box = screen.getByLabelText('Ask a follow-up question')
      fireEvent.change(box, { target: { value: 'Too early?' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      expect(api.streamChat).toHaveBeenCalledTimes(2)
      finish()
      expect(screen.getByRole('heading', { name: 'leave.txt' })).toBeInTheDocument()
    })
  })

  it('uses the library to choose questions on the home page and passages in a conversation', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'vendors.txt' }))
    expect(screen.getByRole('heading', { name: 'Questions about vendors.txt' })).toBeInTheDocument()
    const finish = await ask()
    finish()
    fireEvent.click(screen.getByRole('button', { name: 'vendors.txt' }))
    expect(screen.getByRole('heading', { name: 'vendors.txt' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'roadmap.txt' }))
    expect(screen.getByText('This answer doesn’t cite roadmap.txt.')).toBeInTheDocument()
  })

  it('hides and brings back the source column', async () => {
    render(<App />)
    const finish = await ask()
    finish()
    fireEvent.click(screen.getByRole('button', { name: 'Hide source' }))
    expect(screen.queryByRole('complementary', { name: 'Source' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Source 2' }))
    expect(screen.getByRole('heading', { name: 'vendors.txt' })).toBeInTheDocument()
  })

  it('puts the source inside the turn on phones', async () => {
    screenWidth(true)
    HTMLElement.prototype.scrollIntoView ??= () => {}
    render(<App />)
    const finish = await ask()
    finish()
    const source = screen.getByRole('complementary', { name: 'Source' })
    expect(source.closest('.turn')).toContainElement(screen.getByRole('heading', { name: 'How many days?' }))
  })

  it('does not call the library empty because one request failed', async () => {
    api.apiGetFiles.mockRejectedValue(new Error('offline'))
    render(<App />)
    await screen.findByText('Who supplies Atlas?').catch(() => {})
    expect(screen.queryByText('Add your first document')).not.toBeInTheDocument()
  })
})
