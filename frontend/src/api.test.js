import { afterEach, describe, expect, it, vi } from 'vitest'
import { apiGetDocumentQuestions, apiGetSuggestions, apiUpload, streamChat } from './api.js'

afterEach(() => {
  vi.unstubAllGlobals()
})

// ── Helpers to build a fake fetch Response backed by a controllable SSE stream ──

function sseChunk(payload) {
  return `data: ${JSON.stringify(payload)}\n\n`
}

/** A fake ReadableStream reader that yields the given string chunks, then done. */
function fakeReader(chunks) {
  const encoder = new TextEncoder()
  let i = 0
  return {
    read: vi.fn(async () => {
      if (i < chunks.length) {
        return { value: encoder.encode(chunks[i++]), done: false }
      }
      return { value: undefined, done: true }
    }),
  }
}

function fakeStreamResponse(chunks, { ok = true } = {}) {
  return {
    ok,
    json: async () => ({}),
    body: { getReader: () => fakeReader(chunks) },
  }
}

// ── streamChat ──────────────────────────────────────────────────────────────────

describe('streamChat', () => {
  it('emits tokens via onToken and calls onDone with the final payload', async () => {
    const chunks = [
      sseChunk({ token: 'Hel', done: false }),
      sseChunk({ token: 'lo', done: false }),
      sseChunk({ token: '', done: true, sources: [], model_used: 'x' }),
    ]
    vi.stubGlobal('fetch', vi.fn(async () => fakeStreamResponse(chunks)))

    const tokens = []
    let doneCalled = false
    let donePayload = null

    await streamChat({
      message: 'hi', session_id: 's1',
      onToken: t => tokens.push(t),
      onDone: p => { doneCalled = true; donePayload = p },
      onError: () => { throw new Error('onError should not be called') },
    })

    expect(tokens.join('')).toBe('Hello')
    expect(doneCalled).toBe(true)
    expect(donePayload.model_used).toBe('x')
  })

  it('reassembles an SSE frame split across two reader chunks', async () => {
    const full = sseChunk({ token: 'whole-token', done: false })
    const splitPoint = Math.floor(full.length / 2)
    const chunks = [
      full.slice(0, splitPoint),
      full.slice(splitPoint) + sseChunk({ token: '', done: true }),
    ]
    vi.stubGlobal('fetch', vi.fn(async () => fakeStreamResponse(chunks)))

    const tokens = []
    await streamChat({
      message: 'hi', session_id: 's1',
      onToken: t => tokens.push(t),
      onDone: () => {},
      onError: () => { throw new Error('onError should not be called') },
    })

    expect(tokens.join('')).toBe('whole-token')
  })

  it('silently skips a malformed JSON line instead of crashing the stream', async () => {
    const chunks = [
      'data: {not valid json\n\n',
      sseChunk({ token: 'ok', done: false }),
      sseChunk({ token: '', done: true }),
    ]
    vi.stubGlobal('fetch', vi.fn(async () => fakeStreamResponse(chunks)))

    const tokens = []
    await streamChat({
      message: 'hi', session_id: 's1',
      onToken: t => tokens.push(t),
      onDone: () => {},
      onError: () => { throw new Error('onError should not be called') },
    })

    expect(tokens).toEqual(['ok'])
  })

  it('calls onError when the HTTP response is not ok', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false,
      json: async () => ({ detail: 'boom' }),
    })))

    let errorMsg = null
    await streamChat({
      message: 'hi', session_id: 's1',
      onToken: () => {},
      onDone: () => { throw new Error('onDone should not be called') },
      onError: msg => { errorMsg = msg },
    })

    expect(errorMsg).toBe('boom')
  })
})

describe('streamChat: is the server there at all?', () => {
  // `chat` and `health` are what each address gives; an Error means no connection.
  const failWith = async (chat, health) => {
    vi.stubGlobal('fetch', vi.fn(async url => {
      const reply = String(url).endsWith('/health') ? health : chat
      if (reply instanceof Error) throw reply
      return reply
    }))
    const onError = vi.fn()
    await streamChat({ message: 'hi', session_id: 's1', onToken: () => {}, onDone: () => {}, onError })
    expect(onError).toHaveBeenCalledTimes(1)
    return onError.mock.calls[0][1].unreachable
  }
  const empty500 = { ok: false, status: 500, json: async () => { throw new SyntaxError('empty body') } }

  it('no connection', async () => {
    expect(await failWith(new TypeError('Failed to fetch'), new TypeError('Failed to fetch'))).toBe(true)
  })
  it('the dev proxy answering 500 for a backend that is off', async () => {
    expect(await failWith(empty500, empty500)).toBe(true)
  })
  it('a crash inside a running backend is not "unreachable"', async () => {
    expect(await failWith(empty500, { ok: true })).toBe(false)
  })
  it('a reason given by the backend settles it', async () => {
    expect(await failWith({ ok: false, status: 429, json: async () => ({ detail: 'slow down' }) }, empty500)).toBe(false)
  })
})

describe('streamChat: an answer that stops halfway', () => {
  afterEach(() => { vi.useRealTimers() })

  const ask = reader => {
    vi.stubGlobal('fetch', vi.fn(async url => (
      String(url).endsWith('/health') ? { ok: true } : { ok: true, body: { getReader: () => reader } }
    )))
    const onDone = vi.fn()
    const onError = vi.fn()
    const asked = streamChat({ message: 'hi', session_id: 's1', onToken: () => {}, onDone, onError })
    return { asked, onDone, onError }
  }
  const piece = { value: new TextEncoder().encode(sseChunk({ token: 'Hel', done: false })), done: false }

  it('is reported when the stream ends without its last message', async () => {
    const { asked, onDone, onError } = ask(fakeReader([sseChunk({ token: 'Hel', done: false })]))
    await asked
    expect(onDone).not.toHaveBeenCalled()
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0][1]).toEqual({ unreachable: false, cutOff: true })
  })

  it('is reported when the connection stays open but goes silent', async () => {
    vi.useFakeTimers()
    const cancel = vi.fn(async () => {})
    const read = vi.fn().mockResolvedValueOnce(piece).mockReturnValue(new Promise(() => {}))
    const { asked, onError } = ask({ read, cancel })
    await vi.advanceTimersByTimeAsync(19_000)
    expect(onError).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2_000)
    await asked
    expect(onError.mock.calls[0][1].cutOff).toBe(true)
    expect(cancel).toHaveBeenCalled()
  })

  it('does not count a slow stream as cut off while pieces keep coming', async () => {
    vi.useFakeTimers()
    const last = { value: new TextEncoder().encode(sseChunk({ token: '', done: true })), done: false }
    const after = (ms, v) => () => new Promise(r => setTimeout(() => r(v), ms))
    const read = vi.fn().mockImplementationOnce(after(15_000, piece)).mockImplementationOnce(after(15_000, last))
    const { asked, onDone, onError } = ask({ read })
    await vi.advanceTimersByTimeAsync(31_000)
    await asked
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(onError).not.toHaveBeenCalled()
  })
})

// ── apiGetDocumentQuestions ────────────────────────────────────────────────────

describe('apiGetDocumentQuestions', () => {
  const answer = (body, ok = true, status = 200) =>
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok, status, json: async () => body })))

  it('asks about one document and returns its topics', async () => {
    answer({ topics: [{ label: 'T' }], generated: true })
    await expect(apiGetDocumentQuestions('a b')).resolves.toEqual([{ label: 'T' }])
    expect(fetch).toHaveBeenCalledWith('/suggestions?file_id=a%20b')
  })

  it('throws the reason the server gave', async () => {
    answer({ topics: [], generated: false, message: 'The AI service could not be reached.' })
    await expect(apiGetDocumentQuestions('f1')).rejects.toThrow('The AI service could not be reached.')
  })

  it('says when there were too many requests', async () => {
    answer({}, false, 429)
    await expect(apiGetDocumentQuestions('f1')).rejects.toThrow('Wait a minute')
  })
})

// ── apiGetSuggestions ──────────────────────────────────────────────────────────

describe('apiGetSuggestions', () => {
  it('returns topics/generated from a successful response', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({ topics: [{ label: 'Pricing' }], generated: true }),
    })))

    const result = await apiGetSuggestions()
    expect(result).toEqual({ topics: [{ label: 'Pricing' }], generated: true })
  })

  it('throws on a non-ok response instead of reporting no topics', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 429 })))

    await expect(apiGetSuggestions()).rejects.toThrow('Suggestions failed (429)')
  })
})

// ── apiUpload ──────────────────────────────────────────────────────────────────

describe('apiUpload', () => {
  it('throws the server-provided detail message on failure', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false,
      json: async () => ({ detail: 'File too large' }),
    })))

    await expect(apiUpload(new File(['x'], 'a.txt'))).rejects.toThrow('File too large')
  })

  it('resolves with the parsed JSON body on success', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({ status: 'ok', chunk_count: 3 }),
    })))

    const result = await apiUpload(new File(['x'], 'a.txt'))
    expect(result).toEqual({ status: 'ok', chunk_count: 3 })
  })
})
