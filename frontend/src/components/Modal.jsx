/**
 * Modal.jsx — the dialog shared by Conversations, the Playbook and Stats &
 * maintenance: a centred panel on desktop, a bottom sheet on phones (drag the
 * header down to dismiss).
 *
 * Mount it only while open. It takes focus, keeps Tab inside, closes on
 * Escape or a click on the scrim, and hands focus back on close.
 */

import { useEffect, useId, useLayoutEffect, useRef } from 'react'
import { X } from 'lucide-react'
import { go } from '../motion.js'
import { useSwipeDown } from '../useSwipeDown.js'

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select, textarea, summary, [tabindex]:not([tabindex="-1"])'

export default function Modal({ title, sub, actions, wide = false, onClose, children, className = '' }) {
  const ref = useRef(null)
  const scrimRef = useRef(null)
  const titleId = useId()
  const swipe = useSwipeDown(ref, onClose)

  // Focus the panel itself (not the close button, which would show a focus
  // ring nobody asked for), and return focus to the opener afterwards.
  useEffect(() => {
    const opener = document.activeElement
    ref.current.focus({ preventScroll: true })
    return () => opener?.focus?.({ preventScroll: true })
  }, [])

  useLayoutEffect(() => {
    go(scrimRef.current, { opacity: [0, 1], duration: 250, ease: 'outQuad' })
    go(ref.current, { opacity: [0, 1], translateY: [16, 0], duration: 500, ease: 'outExpo' })
  }, [])

  // Keys stop here: Escape closes this dialog only, and App's shortcuts
  // ("N" for a new conversation) must not act on the page behind it.
  const onKeyDown = e => {
    e.stopPropagation()
    if (e.key === 'Escape') { onClose(); return }
    if (e.key !== 'Tab') return
    const items = [...ref.current.querySelectorAll(FOCUSABLE)].filter(el => el.offsetParent !== null)
    if (!items.length) { e.preventDefault(); return }
    const first = items[0], last = items[items.length - 1]
    if (e.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) {
      e.preventDefault(); last.focus()
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault(); first.focus()
    }
  }

  return (
    <div ref={scrimRef} className="dlg-scrim" onPointerDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div ref={ref} className={`dlg${wide ? ' dlg--wide' : ''} ${className}`} role="dialog" aria-modal="true"
        aria-labelledby={titleId} tabIndex={-1} onKeyDown={onKeyDown}>
        <div className="dlg-top" {...swipe}>
          <div className="dlg-t">
            <h2 id={titleId}>{title}</h2>
            {sub && <p>{sub}</p>}
          </div>
          {actions}
          <button type="button" className="round" onClick={onClose} aria-label={`Close ${title}`}>
            <X size={19} strokeWidth={1.8} className="ico" aria-hidden="true" />
          </button>
        </div>
        <div className="dlg-body">{children}</div>
      </div>
    </div>
  )
}
