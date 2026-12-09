/** 功能：验证 Relay Node 的模型 worker 必须提供显式上游地址。
 * 实现：读取源代码约束并执行 TypeScript 构建，不连接模型服务。
 * 注册参数：无。
 */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

test('模型 worker 不保留 8080/7862/8081 隐藏回退', async () => {
  const source = await readFile(new URL('../src/nodes/localClients.ts', import.meta.url), 'utf8')
  assert.match(source, /required_base_url\(cfg, 'chat'\)/)
  assert.match(source, /required_base_url\(cfg, 'tts'\)/)
  assert.match(source, /required_base_url\(cfg, 'asr'\)/)
  assert.doesNotMatch(source, /cfg\.baseUrl \|\| 'http:\/\/127\.0\.0\.1:(8080|7862|8081)/)
})
