/**
 * App.jsx — Root application component.
 * Fully open — no auth, no login, no user state.
 */

import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import Sidebar         from './components/Sidebar.jsx'
import TopBar          from './components/TopBar.jsx'
import Source          from './components/Source.jsx'
import { ToastStack, useToasts } from './components/Toasts.jsx'
import ChatWindow      from './components/ChatWindow.jsx'
import InputBar        from './components/InputBar.jsx'
import { useCiteLinking } from './useCiteLinking.js'
import PlaybookPanel   from './components/PlaybookPanel.jsx'
import AdminDashboard  from './components/AdminDashboard.jsx'
import HistoryPanel    from './components/HistoryPanel.jsx'
import {
  streamChat, apiGetFiles, apiGetSuggestions, apiGetDocumentQuestions, waitForBackend, apiExportConversation, apiGetConversation,
} from './api.js'
import { turnsToMessages } from './history.js'
import { isBeingReadAgain } from './docs.js'
import { plural } from './text.js'
import { useTheme } from './theme.js'
import { useMedia, NARROW } from './useMedia.js'
import './styles.css'
import './auth-admin.css'


const SUGGEST_RETRIES = 4
const SUGGEST_RETRY_MS = 20_000   // a few tries span the 1-minute rate-limit window

export default function App() {
  // The server keeps each session's turns (follow-ups read them, and they
  // can be reopened from Conversations), so a new conversation needs a new id.
  const [sessionId,    setSessionId]   = useState(() => crypto.randomUUID())
  const [messages,     setMessages]    = useState([])
  const [isLoading,    setIsLoading]   = useState(false)
  const [showPlaybook, setShowPlaybook]= useState(false)
  const [showAdmin,    setShowAdmin]   = useState(false)
  const [showHistory,  setShowHistory] = useState(false)
  const [docsInfo,     setDocsInfo]    = useState({ files: [], total_files: 0, total_chunks: 0 })
  // False until /docs-loaded first answers, so Home doesn't call a library
  // empty before it knows.
  const [docsLoaded,   setDocsLoaded]  = useState(false)
  const [dynTopics,    setDynTopics]   = useState([])
  // False while /suggestions is being asked, so Home can say "finding
  // questions" instead of implying the documents have none.
  const [topicsLoaded, setTopicsLoaded]= useState(false)
  const [backendReady, setBackendReady]= useState(false)
  const [backendStatus,setBackendStatus]=useState('Connecting…')
  // The answer whose source is shown. Each new answer takes over when it
  // finishes, so the source always matches the latest reply until the user
  // picks an earlier one.
  const [selectedId,   setSelectedId]  = useState(null)
  // The passage a citation or the page buttons asked for, on that answer.
  const [passage,      setPassage]     = useState(null)
  // The document chosen on the home page, by file_id.
  const [homeDocId,    setHomeDocId]   = useState(null)

  const cancelStreamRef = useRef(null)
  const [toasts, toast] = useToasts()

  // ── Docs + dynamic suggestions ────────────────────────────────────────────

  const refreshDocs = useCallback(() => {
    return apiGetFiles()
      .then(info => { setDocsInfo(info); setDocsLoaded(true) })
      .catch(() => {})   // keep what we know: one failed request doesn't empty the library
  }, [])

  // A failed request (usually 429 - /suggestions allows 10 a minute) keeps
  // the questions already shown and tries again; it used to clear them, so one
  // rate-limited load hid them until the page was reloaded.
  const suggestRetry = useRef({ timer: null, left: 0 })
  const refreshSuggestions = useCallback((retries = SUGGEST_RETRIES) => {
    clearTimeout(suggestRetry.current.timer)
    suggestRetry.current.left = retries
    setTopicsLoaded(false)      // a document just added isn't one "without questions" yet
    apiGetSuggestions()
      // Always sync from the response, even when generated is false (e.g.
      // the store is now empty after a delete) — gating this on `generated`
      // meant deleting all documents left the old questions stuck on
      // screen forever, since there was never a fresh `true` response to
      // replace them with.
      .then(data => { setDynTopics(data.topics || []); setTopicsLoaded(true) })
      .catch(() => {
        const left = suggestRetry.current.left
        if (left > 0) suggestRetry.current.timer = setTimeout(() => refreshSuggestions(left - 1), SUGGEST_RETRY_MS)
        else setTopicsLoaded(true)
      })
  }, [])
  useEffect(() => () => clearTimeout(suggestRetry.current.timer), [])

  // The "Get questions" button, by file_id. Kept here so it still says what it
  // is doing after another document has been picked and this one picked again.
  const [asking, setAsking] = useState({})
  const getQuestions = useCallback(fileId => {
    setAsking(a => ({ ...a, [fileId]: { busy: true } }))
    apiGetDocumentQuestions(fileId)
      .then(found => {
        setDynTopics(had => {
          const known = new Set(had.flatMap(t => t.prompts || []))
          return [...had, ...found.filter(t => !t.prompts.some(p => known.has(p)))]
        })
        setAsking(a => ({ ...a, [fileId]: undefined }))
      })
      .catch(err => setAsking(a => ({ ...a, [fileId]: { error: err.message } })))
  }, [])

  // Wait for backend, then load initial data
  useEffect(() => {
    waitForBackend(60_000, 1_500).then(ready => {
      if (ready) {
        setBackendReady(true)
        setBackendStatus('')
        refreshDocs()
        refreshSuggestions()
      } else {
        setBackendStatus('Can’t reach the server. Reload to try again.')
      }
    })
  }, [refreshDocs, refreshSuggestions])
  useEffect(() => () => cancelStreamRef.current?.(), [])

  // Scanned PDFs are OCR'd in the background and others may be read again in
  // detail: poll while either is going on. Suggestions are refreshed only when
  // the last scan finishes, as it only becomes searchable at that point.
  const hasProcessing = (docsInfo.files || []).some(f => f.status === 'processing')
  const hasWork = hasProcessing || (docsInfo.files || []).some(isBeingReadAgain)
  const wasProcessingRef = useRef(false)
  useEffect(() => {
    if (!hasWork) return undefined
    const id = setInterval(refreshDocs, 3000)
    return () => clearInterval(id)
  }, [hasWork, refreshDocs])
  useEffect(() => {
    if (wasProcessingRef.current && !hasProcessing) refreshSuggestions()
    wasProcessingRef.current = hasProcessing
  }, [hasProcessing, refreshSuggestions])

  // ── Chat handler ──────────────────────────────────────────────────────────

  const handleSend = useCallback((text) => {
    if (!text.trim() || isLoading) return

    cancelStreamRef.current?.()
    cancelStreamRef.current = null

    const userMsg  = { id: crypto.randomUUID(), role: 'user', content: text }
    const botMsgId = crypto.randomUUID()

    setMessages(prev => [...prev, userMsg, {
      id: botMsgId, role: 'bot', content: '',
      sources: [], intent: 'qa', model_used: 'none',
      latency_ms: 0, flagged: false, streaming: true,
      attempts: 1, reflected: false,
      reflection_reason: 'not_reflected', confidence: 1.0,
      search_queries: [], failure_type: null,
      retrieval_latency_ms: 0, reranker_scores: [], tokens_used: 0,
    }])
    setIsLoading(true)
    setSelectedId(null)   // the source column waits for the new answer
    setHomeDocId(null)

    // Leaving the conversation doesn't cancel the request: the server saves the
    // answer once it is sent, so it can be found under Conversations. But when it
    // ends, it must not touch the conversation now on screen.
    let left = false
    cancelStreamRef.current = () => { left = true }

    streamChat({
      message: text,
      session_id: sessionId,
      onToken(token) {
        if (left) return
        setMessages(prev =>
          prev.map(m => m.id === botMsgId ? { ...m, content: m.content + token } : m)
        )
      },
      onDone(d) {
        if (left) return
        setMessages(prev =>
          prev.map(m => m.id === botMsgId ? {
            ...m,
            sources:              d.sources              || [],
            intent:               d.intent               || 'qa',
            model_used:           d.model_used           || 'none',
            latency_ms:           d.latency_ms           || 0,
            flagged:              d.flagged              || false,
            streaming:            false,
            attempts:             d.attempts             ?? 1,
            reflected:            d.reflected            ?? false,
            reflection_reason:    d.reflection_reason    ?? 'not_reflected',
            confidence:           d.confidence           ?? 1.0,
            search_queries:       d.search_queries       ?? [],
            failure_type:         d.failure_type         ?? null,
            retrieval_latency_ms: d.retrieval_latency_ms ?? 0,
            reranker_scores:      d.reranker_scores      ?? [],
            tokens_used:          d.tokens_used          ?? 0,
          } : m)
        )
        setSelectedId(botMsgId)
        setIsLoading(false)
        cancelStreamRef.current = null
      },
      onError(_reason, { unreachable = false, cutOff = false } = {}) {
        if (left) return
        const content = unreachable
          ? 'Archiva’s server isn’t answering. Check that it is running, then ask again.'
          : cutOff
          ? 'The answer was cut off before all of it arrived. Ask again.'
          : 'Something went wrong. Please try again.'
        setMessages(prev =>
          prev.map(m => m.id === botMsgId
            ? { ...m, content, streaming: false, isError: true }
            : m
          )
        )
        setSelectedId(botMsgId)
        setIsLoading(false)
        cancelStreamRef.current = null
      },
    })
  }, [sessionId, isLoading])

  const handleClearChat = useCallback(() => {
    cancelStreamRef.current?.()
    cancelStreamRef.current = null
    setMessages([])
    setSelectedId(null)
    setHomeDocId(null)
    setIsLoading(false)
    setSessionId(crypto.randomUUID())
  }, [])

  // Reopen a saved conversation and continue it: follow-ups go to the same
  // session, so the server's memory of earlier turns carries on.
  const openConversation = useCallback(async (id) => {
    const { turns } = await apiGetConversation(id)
    cancelStreamRef.current?.()
    cancelStreamRef.current = null
    const restored = turnsToMessages(turns)
    setMessages(restored)
    setPassage(null)   // restored answers reuse ids, so an old page could reappear
    setSessionId(id)
    setSelectedId(restored.filter(m => m.role === 'bot').at(-1)?.id ?? null)
    setIsLoading(false)
  }, [])


  // ── Layout: library menu (phones), source column (wider screens) ─────────

  const narrow = useMedia(NARROW)
  const [theme, setTheme]       = useTheme()
  const [sideOpen, setSideOpen] = useState(false)
  const [sourceOpen, setSourceOpen] = useState(true)
  const hasMessages = messages.length > 0
  useEffect(() => { if (!narrow) setSideOpen(false) }, [narrow])

  const startNewChat = useCallback(() => {
    handleClearChat()
    setSideOpen(false)
    // Ready to type. Not on phones, where the keyboard would cover the page.
    if (!narrow) requestAnimationFrame(() => document.getElementById('ask-home')?.focus())
  }, [handleClearChat, narrow])

  // Escape closes the library menu; "N" starts a new conversation when the
  // user isn't typing somewhere.
  useEffect(() => {
    const onKey = e => {
      if (e.key === 'Escape') { setSideOpen(false); return }
      const typing = e.target.closest?.('input, textarea, select, [contenteditable="true"]')
      if (!typing && !e.metaKey && !e.ctrlKey && !e.altKey && (e.key === 'n' || e.key === 'N')) {
        e.preventDefault()
        startNewChat()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [startNewChat])

  // Resolves once the library list is fresh, so a row being removed stays
  // dimmed until it's actually gone rather than flickering back.
  const docsChanged = useCallback(() => {
    refreshSuggestions()
    return refreshDocs()
  }, [refreshDocs, refreshSuggestions])

  const openPlay  = () => { setShowPlaybook(true); setShowAdmin(false); setShowHistory(false); setSideOpen(false) }
  const openStats = () => { setShowAdmin(true); setShowPlaybook(false); setShowHistory(false); setSideOpen(false) }
  const openHist  = () => { setShowHistory(true); setShowPlaybook(false); setShowAdmin(false); setSideOpen(false) }

  const selectedMsg = messages.find(m => m.id === selectedId && !m.streaming) || null
  const waiting = !selectedMsg && Boolean(messages.at(-1)?.streaming)

  // Asking for a source always reveals it, on every screen size.
  const citeAnswer = useCallback((id, [n] = [1]) => {
    setSelectedId(id)
    setSourceOpen(true)
    setPassage({ id, n, jump: Date.now() })
  }, [])

  // { file name: [passage numbers] } for the answer on screen.
  const cited = useMemo(() => {
    const by = {}
    selectedMsg?.sources?.forEach((s, i) => { (by[s.filename] ??= []).push(i + 1) })
    return by
  }, [selectedMsg])

  // A document in the library: on Home it comes to the front with its own
  // questions; in a conversation its cited passage is shown, if it has one.
  const pickDoc = f => {
    setSideOpen(false)
    if (!hasMessages) setHomeDocId(f.file_id)
    else if (waiting) toast('The answer is still on its way.', 'info')
    else if (cited[f.filename]) citeAnswer(selectedId, cited[f.filename])
    else toast(`This answer doesn’t cite ${f.filename}.`, 'info')
  }
  const homeDoc = docsInfo.files?.find(f => f.file_id === homeDocId) || null

  // "Add documents" on Home: the library's file picker.
  const uploadRef = useRef(null)
  const [sending, setSending] = useState([])      // names of the files being uploaded
  const addDocs = useCallback(() => uploadRef.current?.(), [])

  const busy = isLoading || messages.some(m => m.streaming) || !backendReady
  useCiteLinking(selectedMsg?.id)
  const total = docsInfo.total_files || 0
  const asked = messages.filter(m => m.role === 'user').length
  const summary = `${plural(asked, 'question')}, ${total > 1 ? `all ${total} documents` : plural(total, 'document')}`

  const here = passage?.id === selectedMsg?.id ? passage : null
  const source = (
    <Source key={selectedMsg?.id || 'none'} message={selectedMsg} waiting={waiting} inline={narrow}
      n={here?.n} jump={here?.jump} onTurn={n => setPassage({ id: selectedId, n })} />
  )
  const showColumn = hasMessages && sourceOpen && !narrow

  return (
    <>
      <div className={`shell${showColumn ? ' has-src' : ''}`}>
        <Sidebar
          docsInfo={docsInfo}
          docsLoaded={docsLoaded}
          open={narrow && sideOpen}
          inert={narrow && !sideOpen}
          onClose={() => setSideOpen(false)}
          onNewChat={startNewChat}
          onDocsChanged={docsChanged}
          toast={toast}
          uploadRef={uploadRef}
          onSending={setSending}
          onPickDoc={pickDoc}
          pickedId={hasMessages ? null : homeDoc?.file_id}
          cited={cited}
          onPlaybook={openPlay}
          onStats={openStats}
          onHistory={openHist}
          theme={theme}
          onTheme={setTheme}
        />

        <main className="center" inert={narrow && sideOpen ? '' : undefined}>
          <TopBar
            summary={summary}
            backendStatus={backendStatus}
            hasMessages={hasMessages}
            sourceOpen={sourceOpen}
            menuOpen={sideOpen}
            onMenu={() => setSideOpen(true)}
            onToggleSource={() => setSourceOpen(o => !o)}
            onExport={format => apiExportConversation(sessionId, format).catch(err => toast(err.message, 'err'))}
          />

          <ChatWindow
            messages={messages}
            onSend={handleSend}
            busy={busy}
            topics={dynTopics}
            docsInfo={docsInfo}
            selectedId={selectedMsg?.id}
            sourceOpen={sourceOpen || narrow}
            inlineSource={narrow ? source : null}
            onSelect={citeAnswer}
            onCite={citeAnswer}
            home={{ topicsLoaded, asking, onGetQuestions: getQuestions, docsLoaded, sending, doc: homeDoc, onAllDocs: () => setHomeDocId(null), onAddDocs: addDocs }}
          />

          {hasMessages && (
            <div className="dock">
              <InputBar id="ask-dock" label="Ask a follow-up question" onSend={handleSend} busy={busy} placeholder="Ask a follow-up question" />
            </div>
          )}
        </main>

        {showColumn && source}
      </div>
      <div className={`scrim${narrow && sideOpen ? ' on' : ''}`} onClick={() => setSideOpen(false)} aria-hidden="true" />

      <ToastStack toasts={toasts} />
      {showPlaybook && <PlaybookPanel onClose={() => setShowPlaybook(false)} />}
      {showHistory && (
        <HistoryPanel
          currentId={hasMessages ? sessionId : null}
          onOpen={openConversation}
          onDeleted={id => { if (id === sessionId) handleClearChat() }}
          onClose={() => setShowHistory(false)}
          toast={toast}
        />
      )}
      {showAdmin && (
        <AdminDashboard
          onClose={() => setShowAdmin(false)}
          onDocsChanged={docsChanged}
          toast={toast}
          docCount={total}
        />
      )}
    </>
  )
}
