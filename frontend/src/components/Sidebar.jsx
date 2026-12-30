/**
 * Sidebar.jsx — the Library column: new conversation, the documents, and the
 * low-frequency tools (past conversations, Playbook, stats and library
 * maintenance, light or dark).
 *
 * A fixed column from 900px up; below that it is a slide-in menu, `open`
 * controlled by App.
 */

import { useEffect, useRef } from 'react'
import { BookOpen, Gauge, History, Moon, Plus, Sun, X } from 'lucide-react'
import BrandMark from './BrandMark.jsx'
import Library from './Library.jsx'
import { BRAND } from '../brand.js'

const ICON = { size: 19, strokeWidth: 1.8, className: 'ico', 'aria-hidden': true }

export default function Sidebar({
  docsInfo, docsLoaded, open, inert, onClose, onNewChat, onDocsChanged, toast, uploadRef, onSending, onPickDoc, pickedId, cited,
  onHistory, onPlaybook, onStats, theme, onTheme,
}) {
  const { files = [], total_files: ready = 0 } = docsInfo
  const closeRef = useRef(null)

  // As a menu it takes the keyboard focus when it opens, and gives it back.
  useEffect(() => {
    if (!open) return undefined
    const opener = document.activeElement
    closeRef.current?.focus()
    return () => opener?.focus?.({ preventScroll: true })
  }, [open])

  return (
    <aside id="library" className={`rail${open ? ' open' : ''}`} aria-label="Library" inert={inert ? '' : undefined}>
      <div className="rail-top">
        <span className="name"><BrandMark />{BRAND.name}</span>
        <button type="button" ref={closeRef} className="round rail-close" onClick={onClose} aria-label="Close library">
          <X {...ICON} />
        </button>
      </div>

      <button type="button" className="new" onClick={onNewChat} aria-keyshortcuts="N" title="New conversation (N)">
        <Plus {...ICON} />New conversation
      </button>

      <h2>
        Documents{' '}
        <span className="tabular">{files.length > ready ? `${ready} of ${files.length} ready` : ready || ''}</span>
      </h2>
      <Library docsInfo={docsInfo} loaded={docsLoaded} onDocsChanged={onDocsChanged} toast={toast} uploadRef={uploadRef} onSending={onSending}
        onPick={onPickDoc} pickedId={pickedId} cited={cited} />

      <nav aria-label="Tools">
        <button type="button" className="tool" onClick={onHistory}><History {...ICON} />Conversations</button>
        <button type="button" className="tool" onClick={onPlaybook}><BookOpen {...ICON} />Playbook</button>
        <button type="button" className="tool" onClick={onStats}><Gauge {...ICON} />Stats &amp; maintenance</button>
        <div className="theme" role="group" aria-label="Theme">
          <button type="button" aria-pressed={theme === 'paper'} onClick={() => onTheme('paper')}>
            <Sun {...ICON} size={17} />Light
          </button>
          <button type="button" aria-pressed={theme === 'ink'} onClick={() => onTheme('ink')}>
            <Moon {...ICON} size={17} />Dark
          </button>
        </div>
      </nav>
    </aside>
  )
}
