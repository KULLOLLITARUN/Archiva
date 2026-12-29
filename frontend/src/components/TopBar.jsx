/**
 * TopBar.jsx — above the conversation: how much was asked and of what, export,
 * and showing or hiding the source column. On phones it also carries the
 * library menu. The connection is only mentioned when something is wrong with
 * it; on the home page that is all this bar shows on a wide screen.
 */

import { useEffect, useRef, useState } from 'react'
import { Download, FileDown, FileText, Menu, PanelRight } from 'lucide-react'
import BrandMark from './BrandMark.jsx'
import { apiHealth } from '../api.js'
import { BRAND } from '../brand.js'

const ICON = { size: 19, strokeWidth: 1.8, className: 'ico', 'aria-hidden': true }

/** `starting`: the server hasn't answered App yet. App says so itself, and a check
 *  that failed then would show "Offline" for 30 s after the server came up. */
function useOnline(starting) {
  const [online, setOnline] = useState(true)
  useEffect(() => {
    if (starting) return undefined
    const check = () => apiHealth().then(() => setOnline(true)).catch(() => setOnline(false))
    check()
    const id = setInterval(check, 30_000)
    return () => clearInterval(id)
  }, [starting])
  return online
}

function ExportMenu({ onExport }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    const away = e => { if (!ref.current?.contains(e.target)) setOpen(false) }
    const esc = e => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('pointerdown', away); document.removeEventListener('keydown', esc) }
  }, [open])

  const pick = format => { setOpen(false); onExport(format) }

  return (
    <div className="menu-wrap" ref={ref}>
      <button type="button" className="bar-btn" aria-haspopup="menu" aria-expanded={open}
        aria-label="Export conversation" onClick={() => setOpen(o => !o)}>
        <Download {...ICON} /><span>Export</span>
      </button>
      {open && (
        <div className="menu" role="menu">
          <button type="button" role="menuitem" onClick={() => pick('markdown')}><FileText {...ICON} />Markdown (.md)</button>
          <button type="button" role="menuitem" onClick={() => pick('pdf')}><FileDown {...ICON} />PDF</button>
        </div>
      )}
    </div>
  )
}

export default function TopBar({
  summary, backendStatus, hasMessages, sourceOpen, menuOpen = false, onMenu, onToggleSource, onExport,
}) {
  const online = useOnline(Boolean(backendStatus))
  const status = backendStatus || (online ? '' : 'Offline. Trying to reconnect.')

  return (
    <header className={`bar${hasMessages ? '' : ' bar--home'}`}>
      <button type="button" className="round only-narrow" onClick={onMenu}
        aria-label="Open library" aria-controls="library" aria-expanded={menuOpen}>
        <Menu {...ICON} />
      </button>
      <span className="name only-narrow"><BrandMark />{BRAND.name}</span>
      {hasMessages && <span className="bar-sum">{summary}</span>}
      <span className="bar-status" role="status">{status}</span>
      {hasMessages && <ExportMenu onExport={onExport} />}
      {hasMessages && (
        <button type="button" className="bar-btn only-wide" onClick={onToggleSource}
          aria-expanded={sourceOpen} aria-controls="source">
          <PanelRight {...ICON} /><span>{sourceOpen ? 'Hide source' : 'Show source'}</span>
        </button>
      )}
    </header>
  )
}
