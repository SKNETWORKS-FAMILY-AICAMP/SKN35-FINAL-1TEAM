// Explicit live-server smoke test. Credentials/tokens are never printed or saved.
// TEST_EMAIL and TEST_PASSWORD are required. Creates a read-only OAuth test grant,
// revokes it on completion; the registered OAuth client remains in the server DB.
import { randomBytes, createHash } from 'node:crypto';

const base = process.env.TEST_BASE_URL || 'https://15.164.142.164';
const email = process.env.TEST_EMAIL;
const password = process.env.TEST_PASSWORD;
if (!email || !password) throw new Error('TEST_EMAIL and TEST_PASSWORD required');
const jar = new Map();
async function request(path, { method = 'GET', data, form, token, cookies = true } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (cookies && jar.size) headers.Cookie = [...jar].map(([k, v]) => `${k}=${v}`).join('; ');
  if (data) headers['Content-Type'] = 'application/json';
  if (form) headers['Content-Type'] = 'application/x-www-form-urlencoded';
  const r = await fetch(base + path, { method, headers, redirect: 'manual',
    body: data ? JSON.stringify(data) : form ? new URLSearchParams(form) : undefined,
    signal: AbortSignal.timeout(30000) });
  if (cookies) for (const raw of r.headers.getSetCookie()) {
    const pair = raw.split(';')[0];
    const i = pair.indexOf('=');
    jar.set(pair.slice(0, i), pair.slice(i + 1));
  }
  const body = await r.text();
  let json; try { json = JSON.parse(body); } catch {}
  console.log(JSON.stringify({ method, path: path.split('?')[0], status: r.status,
    error: json?.error, count: Array.isArray(json) ? json.length : undefined }));
  return { r, json };
}
function ok(result, status = 200) {
  if (result.r.status !== status) throw new Error(`Unexpected HTTP ${result.r.status}`);
  return result.json;
}
function params(url) { return Object.fromEntries(new URL(url, base).searchParams); }
let access, refresh, clientId, webToken;
try {
  const login = await request('/api/v1/auth/login', { method: 'POST', data: { email, password } });
  webToken = ok(login).access_token;
  const cookie = login.r.headers.getSetCookie().find(v => v.includes('refresh')) || '';
  console.log(JSON.stringify({ refreshCookie: { secure: /;\s*Secure/i.test(cookie), httpOnly: /;\s*HttpOnly/i.test(cookie), sameSite: cookie.match(/SameSite=([^;]+)/i)?.[1] } }));
  for (const path of ['/users/me', '/companies', '/notifications', '/mcp-auth'])
    ok(await request('/api/v1' + path, { token: webToken }));
  const projects = ok(await request('/api/v1/projects', { token: webToken })).projects;
  console.log(JSON.stringify({ projects: projects.length }));
  if (projects.length) {
    const id = projects[0].project_id;
    for (const path of [`/projects/${id}`, `/documents?project_id=${id}`, `/projects/${id}/audit-logs`])
      ok(await request('/api/v1' + path, { token: webToken }));
  }
  webToken = ok(await request('/api/v1/auth/refresh', { method: 'POST' })).access_token;
  await new Promise((resolve, reject) => {
    const ws = new WebSocket(base.replace('https:', 'wss:') + '/api/v1/notifications/ws');
    const timer = setTimeout(() => { ws.close(); reject(new Error('WebSocket timeout')); }, 15000);
    ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', token: webToken }));
    ws.onmessage = e => { clearTimeout(timer); console.log(JSON.stringify({ websocket: JSON.parse(e.data).type })); ws.close(); resolve(); };
    ws.onerror = () => { clearTimeout(timer); reject(new Error('WebSocket error')); };
  });
  const redirect = 'http://127.0.0.1:18765/callback';
  const scopes = 'mcp:connect documents:read';
  const registered = ok(await request('/mcp/oauth/register', { method: 'POST', data: {
    client_name: 'Deployment read-only smoke 2026-12-23', redirect_uris: [redirect],
    token_endpoint_auth_method: 'none', scope: scopes } }), 201);
  clientId = registered.client_id;
  const verifier = randomBytes(32).toString('base64url');
  const state = randomBytes(32).toString('base64url');
  const resource = base + '/mcp/protocol/';
  const query = new URLSearchParams({ client_id: clientId, redirect_uri: redirect, response_type: 'code',
    code_challenge: createHash('sha256').update(verifier).digest('base64url'), code_challenge_method: 'S256',
    scope: scopes, resource, state });
  const auth = await request('/mcp/oauth/authorize?' + query);
  ok(auth, 303);
  const flow = params(auth.r.headers.get('location'));
  ok(await request('/mcp/oauth/consent?' + new URLSearchParams(flow)));
  const consent = ok(await request('/mcp/oauth/consent', { method: 'POST', form: { ...flow, decision: 'approve', email, password } }));
  const callback = params(consent.redirect_uri);
  if (callback.state !== state || callback.iss !== base + '/mcp/oauth') throw new Error('OAuth callback mismatch');
  const tokens = ok(await request('/mcp/oauth/token', { method: 'POST', form: {
    grant_type: 'authorization_code', code: callback.code, client_id: clientId,
    redirect_uri: redirect, code_verifier: verifier, resource } }));
  access = tokens.access_token; refresh = tokens.refresh_token;
  async function rpc(method, extra = {}) {
    const r = await fetch(base + '/mcp/protocol/', { method: 'POST', headers: {
      Authorization: `Bearer ${access}`, 'Content-Type': 'application/json',
      Accept: 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-03-26' },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, ...extra }), signal: AbortSignal.timeout(30000) });
    const json = await r.json();
    console.log(JSON.stringify({ rpc: method, status: r.status, error: json.error,
      toolError: json.result?.isError, tools: json.result?.tools?.map(t => t.name) }));
    if (r.status !== 200 || json.error || json.result?.isError) throw new Error('MCP RPC failed');
    return json.result;
  }
  await rpc('initialize', { params: { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'deployment-smoke', version: '1.0' } } });
  await rpc('tools/list');
  for (const name of ['whoami', 'list_my_projects']) await rpc('tools/call', { params: { name, arguments: {} } });
  const renewed = ok(await request('/mcp/oauth/token', { method: 'POST', form: {
    grant_type: 'refresh_token', refresh_token: refresh, client_id: clientId, resource } }));
  access = renewed.access_token; refresh = renewed.refresh_token;
  console.log('PASS: authenticated API, WebSocket, OAuth, MCP and refresh');
} finally {
  if (refresh || access) ok(await request('/mcp/oauth/revoke', { method: 'POST', form: { client_id: clientId, token: refresh || access } }));
  if (access) ok(await request('/mcp/protocol/', { token: access }), 401);
  if (webToken) ok(await request('/api/v1/auth/logout', { method: 'POST', token: webToken }), 204);
}
