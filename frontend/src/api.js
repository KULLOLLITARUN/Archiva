/**
 * api.js — Archiva v4 API client.
 * Auth fully removed — all requests are open, no tokens needed.
 */

// Use relative URLs so all requests go through Vite's dev proxy (avoids CORS).
const BASE = import.meta.env.VITE_API_URL || ''

// Safe JSON parse — returns null if body is empty or not JSON
async function safeJson(res) {
  try { return await res.json() } catch { return null }
}

// ── Backend readiness probe ────────────────────────────────────────────────────

/**
 * Poll /health until the backend responds or maxWaitMs elapses.
 * Returns true if the backend came up, false if we timed out.
 */
export async function waitForBackend(maxWaitMs = 60_000, intervalMs = 1_500) {
  const deadline = Date.now() + maxWaitMs
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${BASE}/health`, { signal: AbortSignal.timeout(1_000) })
      if (res.ok) return true
    } catch {
      // ECONNREFUSED or timeout — backend not ready yet, keep polling
    }
    await new Promise(r => setTimeout(r, intervalMs))
  }
  return false
}

/** False when Archiva's server doesn't answer at all. */
async function serverAnswers() {
  try {
    return (await fetch(`${BASE}/health`, { signal: AbortSignal.timeout(3_000) })).ok
  } catch {
    return false
  }
}

// ── Chat SSE stream ────────────────────────────────────────────────────────────

// The backend finishes and checks an answer before it sends the first piece, so
// the pieces follow each other at once. A silence this long means it stopped
// halfway: the dev proxy then keeps the connection open and nothing more comes.
const STREAM_SILENCE_MS = 20_000

/** reader.read(), but fails after STREAM_SILENCE_MS without anything arriving. */
async function readOrGiveUp(reader) {
  let timer
  const silence = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('The answer stopped arriving')), STREAM_SILENCE_MS)
  })
  try {
    return await Promise.race([reader.read(), silence])
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Ends in exactly one onDone(payload) or onError(message, { unreachable, cutOff }):
 * `unreachable` when the server isn't answering, `cutOff` when the answer had
 * started to arrive but not all of it did.
 */
export async function streamChat({ message, session_id, onToken, onDone, onError }) {
  let explained = false
  let reader = null
  try {
    const res = await fetch(`${BASE}/chat/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, session_id }),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({}))
      explained = Boolean(err.detail)
      throw new Error(err.detail || `HTTP ${res.status}`)
    }
    reader = res.body.getReader()
    const decoder = new TextDecoder()
    let   buffer  = ''
    while (true) {
      const { value, done } = await readOrGiveUp(reader)
      if (done) throw new Error('The answer ended early')
      buffer += decoder.decode(value, { stream: true })
      const parts = buffer.split('\n\n')
      buffer = parts.pop() ?? ''
      for (const part of parts) {
        const line = part.trim()
        if (!line.startsWith('data:')) continue
        try {
          const payload = JSON.parse(line.slice(5).trim())
          if (payload.done) { onDone(payload); return }
          if (payload.token) onToken(payload.token)
        } catch {}
      }
    }
  } catch (err) {
    reader?.cancel?.().catch(() => {})   // let go of a connection that is still open
    // The status alone can't tell: with the backend off, the dev proxy replies
    // 500 with an empty body, much like a crash inside a running backend.
    onError(err.message, { unreachable: !explained && !(await serverAnswers()), cutOff: reader !== null })
  }
}

// ── File management ────────────────────────────────────────────────────────────

export async function apiUpload(file) {
  const form = new FormData()
  form.append('file', file)
  const res = await fetch(`${BASE}/upload`, {
    method: 'POST',
    body: form,
  })
  if (!res.ok) {
    const e = await safeJson(res)
    throw new Error(e?.detail || e?.message || `Upload failed (${res.status})`)
  }
  return res.json()
}


export async function apiDeleteFile(fileId) {
  const res = await fetch(`${BASE}/files/${fileId}`, { method: 'DELETE' })
  if (!res.ok) { const e = await safeJson(res); throw new Error(e?.detail || 'Delete failed') }
  return res.json()
}

export async function apiClearAllDocs() {
  const res = await fetch(`${BASE}/documents/clear-all`, { method: 'DELETE' })
  if (!res.ok) { const e = await safeJson(res); throw new Error(e?.detail || 'Clear failed') }
  return res.json()
}

export async function apiGetFiles() {
  const res = await fetch(`${BASE}/docs-loaded`)
  if (!res.ok) throw new Error('Failed to load files')
  return res.json()
}

/** Address of a page of an uploaded PDF, as a picture. */
export const pdfPageUrl = (fileId, page) => `${BASE}/files/${encodeURIComponent(fileId)}/pages/${page}`

/**
 * Where a passage's marked words are on that page: { pages, width, height,
 * has_text, marks }. `parts` is what highlight() returns.
 */
export async function apiFindMarks(fileId, page, parts, signal) {
  const res = await fetch(`${pdfPageUrl(fileId, page)}/marks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ parts }),
    signal,
  })
  if (!res.ok) {
    const e = await safeJson(res)
    throw new Error(typeof e?.detail === 'string' ? e.detail : 'The page could not be opened. Try again in a moment.')
  }
  return res.json()
}

export async function apiReload() {
  const res = await fetch(`${BASE}/reload`, { method: 'POST' })
  if (!res.ok) throw new Error('Reload failed')
  return res.json()
}

// ── Suggestions ────────────────────────────────────────────────────────────────

export async function apiGetSuggestions() {
  const res = await fetch(`${BASE}/suggestions`)
  // A failure (often 429: the endpoint allows 10 a minute) is not "the
  // documents have no topics"; throw so the caller keeps what it has and retries.
  if (!res.ok) throw new Error(`Suggestions failed (${res.status})`)
  const data = await res.json()
  return { topics: data.topics || [], generated: data.generated || false }
}

// New questions about one document. Throws with the reason, in words the page
// can show, whenever there are none to add.
export async function apiGetDocumentQuestions(fileId) {
  let res
  try {
    res = await fetch(`${BASE}/suggestions?file_id=${encodeURIComponent(fileId)}`)
  } catch {
    throw new Error('Can’t reach the server.')
  }
  if (res.status === 429) throw new Error('Too many requests. Wait a minute.')
  const data = res.ok ? await safeJson(res) : null
  if (!data) throw new Error(`The server returned an error (${res.status}).`)
  if (!data.generated) throw new Error(data.message || 'No questions were written.')
  return data.topics || []
}

// ── Admin ──────────────────────────────────────────────────────────────────────

export async function adminGetDocuments() {
  const res = await fetch(`${BASE}/admin/documents`)
  if (!res.ok) throw new Error('Failed to fetch documents')
  return res.json()
}
export async function adminGetStats() {
  const res = await fetch(`${BASE}/admin/stats`)
  if (!res.ok) throw new Error('Failed to fetch stats')
  return res.json()
}
export async function adminDeleteDocument(id) {
  const res = await fetch(`${BASE}/admin/documents/${id}`, { method: 'DELETE' })
  if (!res.ok) { const e = await res.json(); throw new Error(e.detail || 'Failed') }
  return res.json()
}
export async function adminDeleteAllDocuments() {
  const res = await fetch(`${BASE}/admin/bulk-delete/documents`, { method: 'DELETE' })
  if (!res.ok) { const e = await res.json(); throw new Error(e.detail || 'Failed') }
  return res.json()
}

// ── Conversation history ──────────────────────────────────────────────────────

export async function apiListConversations(limit = 30) {
  const res = await fetch(`${BASE}/conversations?limit=${limit}`)
  if (!res.ok) throw new Error('Could not load conversations')
  return (await res.json()).conversations || []
}

export async function apiGetConversation(sessionId) {
  const res = await fetch(`${BASE}/conversations/${encodeURIComponent(sessionId)}`)
  if (!res.ok) { const e = await safeJson(res); throw new Error(e?.detail || 'Could not open the conversation') }
  return res.json()
}

export async function apiDeleteConversation(sessionId) {
  const res = await fetch(`${BASE}/conversations/${encodeURIComponent(sessionId)}`, { method: 'DELETE' })
  if (!res.ok) { const e = await safeJson(res); throw new Error(e?.detail || 'Delete failed') }
  return res.json()
}

// ── Export ────────────────────────────────────────────────────────────────────

export async function apiExportConversation(sessionId, format = 'markdown') {
  const res = await fetch(`${BASE}/conversations/${sessionId}/export?format=${format}`)
  if (!res.ok) {
    const e = await safeJson(res)
    throw new Error(e?.detail || `Export failed (${res.status})`)
  }
  const blob = await res.blob()
  const ext = format === 'pdf' ? 'pdf' : 'md'
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `conversation_${sessionId}.${ext}`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export async function apiHealth() {
  const res = await fetch(`${BASE}/health`)
  if (!res.ok) throw new Error('Server offline')
  return res.json()
}
