import { describe, expect, it } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { nextQuestions, starterQuestions } from './suggest.js'
import ChatWindow from './components/ChatWindow.jsx'

const TOPICS = [
  { label: 'Azure VM Cloning', prompts: ['How do I snapshot the VM disk?', 'Why is the specialized VM clone safe?', 'Which ports does the cloned VM open?'] },
  { label: 'GST Invoice Details', prompts: ['Which bank and UPI ID are on the invoice?', 'What is the invoice total?'] },
  { label: 'Transformer Architecture', prompts: ['How does self-attention differ from RNNs?'] },
]
const convo = (q, a) => [
  { id: 'q1', role: 'user', content: q },
  { id: 'a1', role: 'bot', content: a, streaming: false, sources: [] },
]

describe('starterQuestions', () => {
  const topics = [
    { label: 'A', prompts: ['a1', 'a2', 'a3'], files: ['a.txt', 'a.txt', null] },
    { label: 'B', prompts: ['b1', 'a1'], files: ['b.txt', 'a.txt'] },
  ]

  it('takes one document after the other, and no question twice', () => {
    expect(starterQuestions(topics).map(q => q.prompt)).toEqual(['a1', 'a3', 'b1', 'a2'])
    expect(starterQuestions(topics)[0]).toEqual({ prompt: 'a1', file: 'a.txt' })
  })

  it('can keep to one document', () => {
    expect(starterQuestions(topics, 'a.txt').map(q => q.prompt)).toEqual(['a1', 'a2'])
    expect(starterQuestions(topics, 'c.txt')).toEqual([])
  })

  it('offers a question under every document that answers it, once overall', () => {
    const twins = [{ label: 'A', prompts: ['a1', 'a2'], files: ['a.txt', 'a.txt'], also: [['copy.txt'], []] }]
    expect(starterQuestions(twins, 'copy.txt')).toEqual([{ prompt: 'a1', file: 'copy.txt' }])
    expect(starterQuestions(twins, 'a.txt')).toHaveLength(2)
    expect(starterQuestions(twins)).toHaveLength(2)
  })

  it('mixes the topics when the backend names no files', () => {
    expect(starterQuestions(TOPICS).slice(0, 3).map(q => q.prompt)).toEqual(TOPICS.map(t => t.prompts[0]))
    expect(starterQuestions()).toEqual([])
  })
})

describe('nextQuestions', () => {
  it('ranks questions that share words with the last exchange first', () => {
    const got = nextQuestions(TOPICS, convo('What is the invoice total?', 'The invoice total is 1,250 rupees.'))
    expect(got[0]).toEqual({ label: 'GST Invoice Details', prompt: 'Which bank and UPI ID are on the invoice?' })
  })

  it('never repeats a question already asked in the conversation', () => {
    const got = nextQuestions(TOPICS, convo('What is the invoice total?', 'It is 1,250.')).map(x => x.prompt)
    expect(got).not.toContain('What is the invoice total?')
  })

  it('counts a question asked in nearly the same words as asked', () => {
    const topics = [{ label: 'Equipment', prompts: ['In which city is the pallet wrapper located?', 'What does the pallet wrapper cost?'] }]
    const got = nextQuestions(topics, convo('in what city is the  pallet wrapper', 'Rome.')).map(x => x.prompt)
    expect(got).toEqual(['What does the pallet wrapper cost?'])
  })

  it.each([
    ['When was the contract signed?', 'Who signed the contract?'],
    ['What was revenue in Q1?', 'What was revenue in Q2?'],
    ['What does Acme owe Birch?', 'What does Birch owe Acme?'],
    ['What is the price?', 'What was the price?'],
  ])('still offers a different question in similar words: %s / %s', (asked, other) => {
    expect(nextQuestions([{ label: 'T', prompts: [other] }], convo(asked, 'x'))).toHaveLength(1)
  })

  it('takes at most two from one topic and returns at most three', () => {
    const got = nextQuestions(TOPICS, convo('How do I clone the VM?', 'Snapshot the VM disk, then create the cloned VM.'))
    expect(got).toHaveLength(3)
    expect(got.filter(x => x.label === 'Azure VM Cloning')).toHaveLength(2)
  })

  it('is empty without topics', () => {
    expect(nextQuestions([], convo('q', 'a'))).toEqual([])
  })
})

describe('Ask next in the thread', () => {
  const props = { topics: TOPICS, docsInfo: { files: [], total_files: 3 } }

  it('appears under a finished answer and sends the picked question', () => {
    const sent = []
    render(<ChatWindow {...props} messages={convo('What is the invoice total?', 'The invoice total is 1,250.')}
      onSend={q => sent.push(q)} busy={false} />)
    const group = screen.getByRole('group', { name: 'Ask next' })
    fireEvent.click(group.querySelector('button'))
    expect(sent).toEqual(['Which bank and UPI ID are on the invoice?'])
  })

  it('is hidden while an answer is still coming', () => {
    const msgs = convo('q', '')
    msgs[1].streaming = true
    render(<ChatWindow {...props} messages={msgs} onSend={() => {}} busy />)
    expect(screen.queryByRole('group', { name: 'Ask next' })).not.toBeInTheDocument()
  })
})
