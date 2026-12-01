import { LanguageContext, useTranslation, type Language } from './i18n'
import { useEffect, useState } from 'react'
import { BrowserRouter, Link, NavLink, Navigate, Route, Routes, useLocation } from 'react-router'
import { fetchHealth } from './api/health'
import AnswerChat from './AnswerChat'
import KnowledgeBase from './KnowledgeBase'
import EvaluationPage from './EvaluationPage'
import RetrievalDebug from './RetrievalDebug'
import EnvironmentPage from './EnvironmentPage'

const pages = [
  { path: '/chat', name: '知识问答', icon: '◇' },
  { path: '/kb', name: '知识库', icon: '▤' },
  { path: '/debug', name: '检索调试', icon: '⌕' },
  { path: '/eval', name: '质量评估', icon: '✓' },
  { path: '/env', name: '环境检查', icon: '⚙' },
]

const examples = [
  { title: '查设备参数', question: 'X200 的功率是多少？', icon: '▧' },
  { title: '查处理步骤', question: '设备出现 E102 告警，应该先检查什么？', icon: '⌕' },
  { title: '查售后政策', question: '2025 年 12 月下单、2026 年 1 月签收的 X200，保修多久？', icon: '□' },
]

function ConnectionStatus() {
  const t = useTranslation()
  const [status, setStatus] = useState<'checking' | 'connected' | 'failed'>('checking')

  useEffect(() => {
    let active = true
    fetchHealth().then(
      (result) => { if (active) setStatus(result) },
      () => { if (active) setStatus('failed') },
    )
    return () => { active = false }
  }, [])

  const labels = {
    checking: t("检查连接中"),
    connected: t("已连接（仅进程）"),
    failed: t("请求失败"),
  }
  return <span className={`connection ${status}`} role="status">{labels[status]}</span>
}

function ChatPage({ question, setQuestion }: {
  question: string
  setQuestion: (value: string) => void
}) {
  const t = useTranslation()
  return (
    <AnswerChat question={question} setQuestion={setQuestion}>
      <div className="hero">
        <span className="hero-logo app-mark" aria-hidden="true">R</span>
        <h1>{t("你好，有什么可以帮你？")}</h1>
        <p>{t("从设备资料中查参数、找步骤、核对售后政策。")}<br />{t("答案附上引用，方便你回到原文确认。")}</p>
        <div className="examples">
          {examples.map(({ title, question: example, icon }) => (
            <button className="example" type="button" key={title} onClick={() => setQuestion(example)}>
              <span className="app-icon" aria-hidden="true">{icon}</span>
              <strong>{t(title)}</strong>
              <span>{t(example)}</span>
            </button>
          ))}
        </div>
        <Link to="/kb">{t("还没有资料？先去知识库上传 →")}</Link>
      </div>
    </AnswerChat>
  )
}

function Workspace({ language, setLanguage }: { language: Language; setLanguage: (value: Language) => void }) {
  const t = useTranslation()
  const { pathname } = useLocation()
  const [question, setQuestion] = useState('')
  const [chatKey, setChatKey] = useState(0)
  const page = pages.find(({ path }) => path === pathname) ?? pages[0]

  return (
    <div className="workspace">
      <aside className="sidebar">
        <Link className="brand" to="/chat">
          <span className="app-mark" aria-hidden="true">R</span>
          <span><strong>{t("设备知识库")}</strong><small>{t("RAG 学习工作台")}</small></span>
        </Link>
        <Link className="new-chat" to="/chat" onClick={() => { setQuestion(''); setChatKey((key) => key + 1) }}>
          <span className="app-icon" aria-hidden="true">+</span> {t("新对话")}
        </Link>
        <nav aria-label={t("工作台导航")}>
          {pages.map(({ path, name, icon }) => (
            <NavLink key={path} to={path} className="nav-link">
              <span className="app-icon" aria-hidden="true">{icon}</span>
              {t(name)}
            </NavLink>
          ))}
        </nav>
      </aside>
      <main className="main">
        <header className="top">
          <div className="breadcrumb">{t("工作空间 /")} <strong>{t(page.name)}</strong></div>
          <div className="badges"><span className="project">{t("RAG · 实操项目")}</span><ConnectionStatus />
            <label className="language-switch">
              <span>{t("界面语言")}</span>
              <select value={language} onChange={(event) => setLanguage(event.target.value === 'en' ? 'en' : 'zh')}>
                <option value="zh" lang="zh-CN">中文</option>
                <option value="en" lang="en">English</option>
              </select>
            </label>
          </div>
        </header>
        <Routes>
          <Route path="/chat" element={<ChatPage key={chatKey} question={question} setQuestion={setQuestion} />} />
          <Route path="/kb" element={<KnowledgeBase />} />
          <Route path="/debug" element={<RetrievalDebug />} />
          <Route path="/eval" element={<EvaluationPage />} />
          <Route path="/env" element={<EnvironmentPage />} />
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
      </main>
    </div>
  )
}

export default function App() {
  const [language, setLanguage] = useState<Language>(() => localStorage.getItem('rag-ui-language') === 'en' ? 'en' : 'zh')
  useEffect(() => {
    localStorage.setItem('rag-ui-language', language)
    document.documentElement.lang = language === 'en' ? 'en' : 'zh-CN'
    document.title = language === 'en' ? 'Equipment Knowledge Base' : '设备知识库'
  }, [language])
  return <LanguageContext.Provider value={language}>
    <BrowserRouter><Workspace language={language} setLanguage={setLanguage} /></BrowserRouter>
  </LanguageContext.Provider>
}
