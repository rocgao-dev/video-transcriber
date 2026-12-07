// 把"单条视频 ID"解析成所属合集 ID：VIDEO_IDS=111,222
// 在页面上下文主动调详情接口（带 cookie），拿 aweme_detail.mix_info.mix_id
// 输出 WORK_DIR/mix_resolve.json：{ "<video_id>": {"mix_id","mix_name","episodes"} }
const fs = require('fs');
const path = require('path');
const sleep = ms => new Promise(r => setTimeout(r, ms));

const VIDS = (process.env.VIDEO_IDS || '').split(',').map(s => s.trim()).filter(Boolean);
const PORT = process.env.CDP_PORT || '9222';
const WORK = process.env.WORK_DIR || __dirname;
if (!VIDS.length) { console.error('FAIL 缺少 VIDEO_IDS'); process.exit(1); }

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
    const c = new CDP(ws);
    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.id && c.pending.has(m.id)) {
        const p = c.pending.get(m.id); c.pending.delete(m.id);
        m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
      }
    };
    return c;
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout ' + method)); } }, 40000);
    });
  }
  async eval(expr) {
    const r = await this.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
    return r.result.value;
  }
}

const DETAIL = id => `(async()=>{
  const u = new URL('https://www.douyin.com/aweme/v1/web/aweme/detail/');
  const q = {device_platform:'webapp',aid:'6383',channel:'channel_pc_web',aweme_id:'${id}',
    update_version_code:'170400',pc_client_type:'1',pc_libra_divert:'Windows',version_code:'170400',version_name:'17.4.0'};
  Object.entries(q).forEach(([k,v])=>u.searchParams.set(k,v));
  const r = await fetch(u.toString(), {headers:{referer:location.href}, credentials:'include'});
  const j = await r.json(); const d = j.aweme_detail || {};
  const mi = d.mix_info || {};
  return JSON.stringify({ok: !!d.aweme_id, status: r.status,
    mix_id: mi.mix_id || null, mix_name: mi.mix_name || null,
    episodes: ((mi.statis||{}).updated_to_episode) || null, desc: (d.desc||'').slice(0,80)});
})()`;

(async () => {
  const tabs = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
  let tab = tabs.find(t => t.type === 'page' && t.url.includes('douyin.com'));
  if (!tab) {
    tab = tabs.find(t => t.type === 'page');
    if (!tab) {
      tab = await (await fetch(`http://127.0.0.1:${PORT}/json/new?` + encodeURIComponent('about:blank'), { method: 'PUT' })).json();
    }
  }
  const c = await CDP.connect(tab.webSocketDebuggerUrl);

  // 确保落在 douyin 源（否则 fetch 跨域）
  const here = await c.eval('location.href').catch(() => '');
  if (!here || !here.includes('douyin.com')) {
    await c.send('Page.enable');
    await c.send('Page.navigate', { url: `https://www.douyin.com/video/${VIDS[0]}` });
    for (let i = 0; i < 20; i++) {
      await sleep(500);
      const h = await c.eval('location.href').catch(() => '');
      if (h && h.includes('douyin.com')) break;
    }
  }

  const out = {};
  for (const vid of VIDS) {
    let r = { ok: false, mix_id: null };
    try { r = JSON.parse(await c.eval(DETAIL(vid))); }
    catch (e) { r = { ok: false, err: e.message }; }
    out[vid] = { mix_id: r.mix_id || null, mix_name: r.mix_name || null,
                 episodes: r.episodes || null, desc: r.desc || null };
    console.log(r.mix_id ? `MIX ${vid} ${r.mix_id} ${r.mix_name || ''}` : `SINGLE ${vid}`);
    await sleep(300);
  }
  fs.writeFileSync(path.join(WORK, 'mix_resolve.json'), JSON.stringify(out, null, 2), 'utf8');
  console.log('DONE resolved', Object.keys(out).length);
  c.ws.close();
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
