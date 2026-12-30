'use client'

import { useEffect, useState, type FormEvent } from 'react'
import { data, message } from '../lib/api'
import { profile, type DocumentSelection, type Session } from '../lib/schema'
import { Icon } from './icons'
import { Modal, Problem, useAction } from './controls'
import Consultation from './consultation'
import { Library, Reader } from './library'
import Evaluation from './evaluation'
import Upload from './upload'

type View = 'ask' | 'book' | 'chart' | 'upload'
const views: Record<View, string> = { ask: '问答咨询', book: '政策检索', chart: '评测结果', upload: '上传文档' }

function Login({ close, onLogin }: { close: () => void, onLogin: (token: string, publish: boolean) => void }) {
  const action = useAction()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const token = String(new FormData(event.currentTarget).get('token')).trim()
    if (!token || /\s/.test(token)) {
      setError('请输入不含空格的访问令牌。')
      return
    }
    const signal = action.start()
    setBusy(true)
    setError('')
    try {
      const result = await data('me', null, profile, { signal, headers: { Authorization: 'Bearer ' + token } })
      if (!signal.aborted) onLogin(token, result.can_publish)
    } catch (error) {
      if (!signal.aborted) {
        setError(message(error))
        setBusy(false)
      }
    }
  }
  return <Modal name="身份验证" onClose={close}>
    <form className="login" onSubmit={signIn} autoComplete="off">
      <p>公开政策可直接查阅。访问受限资料或上传文档，请输入工作人员令牌。</p>
      <label>访问令牌<input type="password" name="token" required maxLength={2048} autoComplete="off" /></label>
      <small><Icon name="lock" size={14} />令牌仅保存在当前页面内存中，刷新后清除。</small>
      {error && <Problem>{error}</Problem>}
      <button className="primary" disabled={busy}>{busy ? '正在验证…' : '验证并登录'}</button>
    </form>
  </Modal>
}

type Identity = Session | 'expired'

function Desk({ identity, setIdentity }: { identity: Identity, setIdentity: (value: Identity) => void }) {
  const session = identity === 'expired' ? null : identity
  const [view, setView] = useState<View>('ask')
  const [login, setLogin] = useState(false)
  const [selection, inspect] = useState<DocumentSelection | null>(null)

  function selectPage(page: View) {
    setView(page)
    window.scrollTo(0, 0)
  }
  function nav(page: View) {
    return <button aria-current={view === page ? 'page' : undefined} onClick={() => selectPage(page)}>
      <Icon name={page} />{views[page]}
    </button>
  }

  return <div className="shell">
    <a className="skip" href="#main">跳到主要内容</a>
    <header className="masthead">
      <div className="bar">
        <button className="brand" onClick={() => selectPage('ask')} aria-label="CivicKB 首页">CivicKB</button>
        <nav aria-label="主要功能">
          {nav('ask')}{nav('book')}{nav('chart')}{session?.canPublish && nav('upload')}
        </nav>
        <div className="account">
          <span>{session ? session.canPublish ? '发布人员' : '工作人员' : '公开访问'}</span>
          {session ? <button className="secondary" onClick={() => setIdentity(null)}><Icon name="logout" />退出登录</button>
            : <button className="secondary" onClick={() => setLogin(true)}><Icon name="user" />身份验证</button>}
        </div>
      </div>
    </header>
    <main id="main" tabIndex={-1}>
      {identity === 'expired' && <Problem>访问令牌已过期，已清除当前会话。可重新验证身份或继续公开访问。
        <button className="text-button" onClick={() => setIdentity(null)}>知道了</button>
      </Problem>}
      <div hidden={view !== 'ask'}><Consultation session={session} inspect={inspect} /></div>
      {view === 'book' && <Library session={session} inspect={inspect} />}
      {view === 'chart' && <Evaluation session={session} />}
      {view === 'upload' && session?.canPublish && <Upload session={session} inspect={inspect} />}
    </main>
    <footer className="foot">
      <span><Icon name="info" size={16} />岚川市及全部政策均为虚构，仅供演示，请勿作为办事依据。</span>
      <span>CivicKB · 合成数据</span>
    </footer>
    {login && <Login close={() => setLogin(false)}
      onLogin={(token, canPublish) => setIdentity({ token, canPublish, expire: () => setIdentity('expired') })} />}
    {selection && <Reader session={session} {...selection} close={() => inspect(null)} />}
  </div>
}

export default function Workspace() {
  const [identity, setIdentity] = useState<Identity>(null)
  useEffect(() => {
    function forget() { setIdentity(null) }
    window.addEventListener('pagehide', forget)
    return () => window.removeEventListener('pagehide', forget)
  }, [])
  return <Desk key={identity && identity !== 'expired' ? 'signed-in' : 'public'} identity={identity} setIdentity={setIdentity} />
}
