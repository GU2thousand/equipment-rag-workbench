export async function fetchHealth(): Promise<'connected'> {
  const response = await fetch('/api/health')
  if (response.status !== 200) {
    throw new Error(`健康检查返回 HTTP ${response.status}`)
  }

  const body = await response.json()
  if (
    body?.status !== 'ok' ||
    body.service !== 'rag-backend' ||
    body.verification !== 'process_only'
  ) {
    throw new Error('健康检查响应不符合约定')
  }

  return 'connected'
}
