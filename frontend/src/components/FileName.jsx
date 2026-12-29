import { Fragment } from 'react'

/** FileName.jsx: a file name in full, allowed to wrap after "_" and "-" so it never has to be cut. */
export default function FileName({ children }) {
  return children.split(/(?<=[_-])/).map((part, i) => <Fragment key={i}>{i > 0 && <wbr />}{part}</Fragment>)
}
