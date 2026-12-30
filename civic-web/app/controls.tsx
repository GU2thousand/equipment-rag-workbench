import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { z } from 'zod'
import { data, message } from '../lib/api'
import type { Session } from '../lib/schema'
import { Icon } from './icons'

export const demoDay = '2026-10-01'
export const regions = ['云溪区', '石桥区', '杉浦县', '市级']
export const recipients = ['不限', '个人', '企业', '家庭', '社会组织', '个体工商户']

type Outcome<T> = { kind: 'pending' } | { kind: 'ready', value: T } | { kind: 'error', error: string }

export function useRead<T>(path: string, session: Session, schema: z.ZodType<T>): Outcome<T> {
  const [state, setState] = useState<Outcome<T>>({ kind: 'pending' })
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setState({ kind: 'pending' })
    data(path, session, schema, { signal }).then(
      value => { if (!signal.aborted) setState({ kind: 'ready', value }) },
      error => { if (!signal.aborted) setState({ kind: 'error', error: message(error) }) },
    )
    return () => controller.abort()
  }, [path, schema, session])
  return state
}

export function useAction() {
  const current = useRef<AbortController | null>(null)
  useEffect(() => () => current.current?.abort(), [])
  function start() {
    current.current?.abort()
    current.current = new AbortController()
    return current.current.signal
  }
  return { start, cancel: () => current.current?.abort() }
}

export function Modal({ name, onClose, children }: { name: string, onClose: () => void, children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    return () => node?.close()
  }, [])
  return <dialog ref={dialog} aria-label={name} onCancel={onClose}>
    <div className="modal-top">
      <strong>{name}</strong>
      <button className="icon-button" aria-label="关闭" onClick={onClose}><Icon name="close" size={22} /></button>
    </div>
    {children}
  </dialog>
}

export function Loading({ children }: { children: ReactNode }) {
  return <p className="loading" role="status"><span className="spinner" />{children}</p>
}

export function Problem({ children }: { children: ReactNode }) {
  return <p className="problem" role="alert"><Icon name="info" />{children}</p>
}

export function Hero({ title, subtitle }: { title: string, subtitle: string }) {
  return <div className="subhead">
    <h1>{title}</h1><p>{subtitle}</p>
  </div>
}
