/** InputBar.jsx: the question box, a text area that grows with what is typed. */

import { useState, useRef, useCallback, useEffect } from 'react'

const MAX_HEIGHT = 200   // matches .field textarea max-height

export default function InputBar({ onSend, busy, placeholder = 'Type a question', id = 'ask', label = null }) {
  const [value, setValue] = useState('')
  const textareaRef = useRef(null)

  // Auto-resize
  useEffect(() => {
    const ta = textareaRef.current
    if (!ta) return
    ta.style.height = 'auto'
    ta.style.height = Math.min(ta.scrollHeight, MAX_HEIGHT) + 'px'
  }, [value])

  // While an answer is on its way the next question can already be typed, just
  // not sent: disabling the box would drop the cursor and the half-typed text.
  const handleSend = useCallback(() => {
    const trimmed = value.trim()
    if (!trimmed) { textareaRef.current?.focus(); return }
    if (busy) return
    onSend(trimmed)
    setValue('')
  }, [value, busy, onSend])

  const handleKey = useCallback((e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }, [handleSend])

  return (
    <div className="field">
      {label && <label htmlFor={id} className="sr">{label}</label>}
      <textarea
        id={id}
        ref={textareaRef}
        placeholder={placeholder}
        value={value}
        onChange={e => setValue(e.target.value)}
        onKeyDown={handleKey}
        rows={1}
      />
      <button type="button" className="btn" onClick={handleSend} disabled={busy}>Ask</button>
    </div>
  )
}
