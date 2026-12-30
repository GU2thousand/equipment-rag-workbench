import type { Metadata } from 'next'
import type { ReactNode } from 'react'
import './globals.css'

export const metadata: Metadata = {
  title: '岚川市政务知识库 · CivicKB',
  description: '岚川市合成政策问答与文档检索演示。所有资料均为虚构。',
}

export default function Layout({ children }: { children: ReactNode }) {
  return <html lang="zh-CN"><body>{children}</body></html>
}
