/**
 * 业务能力HTTP适配器。注册参数cfg只允许服务端固定的回环上游；客户端仅可选白名单路径。
 * 支持JSON、附件上传和结果附件，复用Hub的任务协议，不开放任意代理、shell或关机接口。
 */
import type { worker_config } from '../common/configLoader';
import type { capability_handler } from './capabilityRunner';

export class BusinessHttpAdapter {
  /** cfg为固定服务端配置，name为当前能力身份，默认请求超时30秒。 */
  constructor(private cfg: worker_config, private name: string) {}

  /** 无参数；返回可注册到能力容器的处理器，网络错误只影响本次任务。 */
  make_handler(): capability_handler {
    return async ctx => {
      const input = ctx.input || {};
      const plugin = this.cfg.mode === 'synlove-plugin';
      const weather = plugin && this.name === 'plugins';
      const method = weather ? 'POST' : String(input.method || 'GET');
      const path = weather ? '/mcp' : String(input.path || '');
      if (plugin && !weather && !['video', 'webCollection'].includes(this.name))
        return { error: 'invalid_plugin_capability' };
      // facts角色只承载已归属Facts的通知状态，不能借此调用旧业务执行或系统管理路径。
      const read = method === 'GET' && (plugin
        ? /^\/(?:health|v1\/files\/[a-f0-9]{32}(?:\.[a-zA-Z0-9]{1,10})?)$/.test(path)
        : this.name === 'facts'
        ? /^\/(?:health|v1\/facts\/notifications)$/.test(path)
        : /^\/(?:health|v1\/(?:tools|snapshot|operations\/[a-zA-Z0-9_-]{1,100}|files\/[a-f0-9]{32}(?:\.[a-zA-Z0-9]{1,10})?))$/.test(path));
      const write = method === 'POST' && (plugin
        ? /^\/(?:mcp|v1\/files\?suffix=\.[a-zA-Z0-9]{1,10})$/.test(path)
        : this.name === 'facts'
        ? /^\/v1\/facts\/notifications(?:\/[a-f0-9]{64}\/ack)?$/.test(path)
        : /^\/v1\/(?:rpc|files\?suffix=\.[a-zA-Z0-9]{1,10})$/.test(path));
      if (!read && !write) return { error: 'invalid_business_route' };
      const base = new URL(this.cfg.baseUrl || '');
      if (base.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(base.hostname) ||
          base.username || base.password) return { error: 'invalid_business_upstream' };
      const headers: Record<string, string> = { 'content-type': 'application/json' };
      if (ctx.traceparent) headers.traceparent = ctx.traceparent;
      const key = this.cfg.apiKeyEnv ? process.env[this.cfg.apiKeyEnv] : '';
      if (key) headers.authorization = `Bearer ${key}`;
      let body: string | Buffer | undefined;
      if (method === 'POST') {
        if (weather) {
          const rpc = input.mcp;
          if (rpc?.jsonrpc !== '2.0' || rpc.method !== 'tools/call' ||
              !['weather_search', 'weather_forecast'].includes(rpc.params?.name))
            return { error: 'invalid_weather_tool' };
          body = JSON.stringify(rpc);
        } else if (path.startsWith('/v1/files?')) {
          if (ctx.uploads.length !== 1) return { error: 'one_upload_required' };
          body = ctx.uploads[0].data;
          headers['content-type'] = 'application/octet-stream';
        } else {
          const value = input.body && typeof input.body === 'object'
            ? structuredClone(input.body) as Record<string, any> : {};
          if (plugin && this.name === 'webCollection' && value.method === 'tools/call' &&
              value.params?.name === 'crawler_fetch') {
            value.params.arguments ??= {};
            value.params.arguments.mode ??= 'browser';
          }
          body = JSON.stringify(value);
        }
      }
      if (ctx.cancelled()) return { error: 'cancelled' };
      const target = weather ? '/mcp/weather' : plugin && path === '/mcp'
        ? `/mcp/${this.name === 'video' ? 'video' : 'crawler'}` : path;
      const res = await fetch(new URL(target, base.origin), {
        method, headers, body, redirect: 'error',
        signal: AbortSignal.timeout(this.cfg.timeoutMs || 30000),
      });
      if (weather && !res.ok) return { error: `weather_http_${res.status}` };
      if (path.startsWith('/v1/files/') && res.ok) {
        let size = 0;
        let pending: Buffer | null = null;
        if (res.body) for await (const chunk of res.body as any) {
          const next = Buffer.from(chunk);
          size += next.length;
          if (size > 256 * 1024 * 1024) throw new Error('business_file_too_large');
          if (pending) ctx.emit_chunk(pending, false,
            { aidx: 0, mimeType: 'application/octet-stream', kind: 'file' });
          pending = next;
        }
        ctx.emit_chunk(pending || Buffer.alloc(0), true,
          { aidx: 0, mimeType: 'application/octet-stream', kind: 'file' });
        return { payload: { status: res.status, binary: true, service: this.name } };
      }
      // 限制读取总量，不能先arrayBuffer再检查而被超大响应耗尽内存。
      const chunks: Buffer[] = [];
      let size = 0;
      if (res.body) for await (const chunk of res.body as any) {
        size += chunk.length;
        if (size > 32 * 1024 * 1024) {
          throw new Error('business_response_too_large');
        }
        chunks.push(Buffer.from(chunk));
      }
      const data = Buffer.concat(chunks);
      let json: unknown;
      try { json = JSON.parse(data.toString('utf8')); }
      catch { return { error: 'invalid_business_json' }; }
      if (weather) {
        if (!json || typeof json !== 'object' || Array.isArray(json))
          return { error: 'invalid_weather_json' };
        return { payload: json as Record<string, unknown> };
      }
      return { payload: { status: res.status, body: json, service: this.name } };
    };
  }
}
