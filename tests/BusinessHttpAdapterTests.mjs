/** 功能：验证Facts通知中继的固定路由、认证注入与上游隔离；仅访问随机回环HTTP。注册参数无。 */
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'

const { BusinessHttpAdapter } = createRequire(import.meta.url)('../relayNode/dist/nodes/BusinessHttpAdapter.js')

class BusinessHttpAdapterTests {
  /** method/path/body为测试请求；返回不访问真实中继的能力上下文。 */
  context(method, path, body = {}) {
    return { input: { method, path, body }, uploads: [], cancelled: () => false, emit_chunk: () => {} }
  }

  /** 无参数；真实HTTP验证通知三项操作，危险及跨角色路径不得访问上游。 */
  async run_tests() {
    const received = []
    const server = createServer((req, res) => {
      req.resume()
      req.on('end', () => {
        received.push({ path: req.url, key: req.headers.authorization })
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify({ ok: true }))
      })
    })
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
    process.env.FACTS_RELAY_FIXTURE_KEY = 'fixture'
    try {
      const config = { baseUrl: `http://127.0.0.1:${server.address().port}`, apiKeyEnv: 'FACTS_RELAY_FIXTURE_KEY' }
      const handler = new BusinessHttpAdapter(config, 'facts').make_handler()
      const base = '/v1/facts/notifications'
      for (const ctx of [this.context('GET', base), this.context('POST', base, { key: 'event', text: '通知' }),
                         this.context('POST', `${base}/${'a'.repeat(64)}/ack`)]) {
        assert.equal((await handler(ctx)).payload.status, 200)
      }
      for (const path of ['/v1/rpc', '/v1/shutdown', '/v1/files', `${base}/../presence`,
                          `${base}?path=private`, '//example.invalid/private']) {
        assert.equal((await handler(this.context('POST', path))).error, 'invalid_business_route')
      }
      assert.equal((await handler(this.context('DELETE', base))).error, 'invalid_business_route')
      assert.equal((await new BusinessHttpAdapter(config, 'video').make_handler()(this.context('GET', base))).error,
                   'invalid_business_route')
      assert.equal((await new BusinessHttpAdapter(config, 'scheduler').make_handler()(
        this.context('GET', '/v1/notifications'))).error, 'invalid_business_route')
      assert.equal((await new BusinessHttpAdapter(config, 'crawlerCenter').make_handler()(
        this.context('POST', `/v1/notifications/${'a'.repeat(64)}/ack`))).error, 'invalid_business_route')
      assert.equal((await new BusinessHttpAdapter({ baseUrl: 'http://example.invalid' }, 'facts').make_handler()(
        this.context('GET', base))).error, 'invalid_business_upstream')
      assert.equal(received.length, 3)
      assert.ok(received.every(row => row.key === 'Bearer fixture'))
      console.log(JSON.stringify({ passed: true, acceptedRequests: 3, rejectedRoutes: 11 }))
    } finally {
      delete process.env.FACTS_RELAY_FIXTURE_KEY
      await new Promise(resolve => server.close(resolve))
    }
  }
}

await new BusinessHttpAdapterTests().run_tests()
