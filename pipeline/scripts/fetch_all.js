// 抓取合集清单（在页面上下文 fetch，绕过动态签名）。参数来自环境变量。
const fs = require('fs');
const path = require('path');
const sleep = ms => new Promise(r => setTimeout(r, ms));
// 支持多个合集：MIX_IDS=111,222,333（逗号分隔）；仍兼容单个 MIX_ID
const MIXES = (process.env.MIX_IDS || process.env.MIX_ID || '')
  .split(',').map(s => s.trim()).filter(Boolean);
const PORT = process.env.CDP_PORT || '9222';
const WORK = process.env.WORK_DIR || __dirname;
if (!MIXES.length) { console.error('FAIL 缺少 MIX_ID / MIX_IDS'); process.exit(1); }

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

const FETCH_PAGE = (mixid, cursor) => `(async()=>{
  const u = new URL('https://www.douyin.com/aweme/v1/web/mix/aweme/');
  const q = {device_platform:'webapp',aid:'6383',channel:'channel_pc_web',mix_id:'${mixid}',
    cursor:'${cursor}',count:'20',update_version_code:'170400',pc_client_type:'1',pc_libra_divert:'Windows',
    support_h265:'0',support_dash:'0',cpu_core_num:'8',version_code:'170400',version_name:'17.4.0'};
  Object.entries(q).forEach(([k,v])=>u.searchParams.set(k,v));
  const r = await fetch(u.toString(), {headers:{'referer':location.href},credentials:'include'});
  const txt = await r.text();
  try { const j = JSON.parse(txt); return JSON.stringify({ok:true,status:r.status,list:j.aweme_list||[],cursor:j.cursor,has_more:j.has_more,total:j.total}); }
  catch(e){ return JSON.stringify({ok:false,status:r.status,head:txt.slice(0,200)}); }
})()`;

(async () => {
  const tabs = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
  const tab = tabs.find(t => t.url.includes('douyin.com')) || tabs[0];
  if (!tab) { console.error('FAIL 无可用 CDP 标签页'); process.exit(1); }
  const c = await CDP.connect(tab.webSocketDebuggerUrl);

  // 必须落在 douyin 源，否则页面内 fetch 跨域被拦（合集列表会抓空）
  const here = await c.eval('location.href').catch(() => '');
  if (!here || !here.includes('douyin.com')) {
    await c.send('Page.enable');
    await c.send('Page.navigate', { url: 'https://www.douyin.com/' });
    for (let i = 0; i < 20; i++) {
      await sleep(500);
      const h = await c.eval('location.href').catch(() => '');
      if (h && h.includes('douyin.com')) break;
    }
  }

  let all = [], seen = new Set();
  for (const MIX of MIXES) {
    let cursor = 0, page = 0, hasMore = true;
    console.log('MIX', MIX, 'start');
    while (hasMore && page < 30) {
      const raw = await c.eval(FETCH_PAGE(MIX, cursor));
      const j = JSON.parse(raw);
      if (!j.ok) { console.log('ERR mix', MIX, 'page', page, j.status, j.head); break; }
      let added = 0;
      for (const a of j.list) {
        const id = a.aweme_id;
        if (!id || seen.has(id)) continue;
        seen.add(id); added++;
        const v = (a.video || {});
        const play = (v.play_addr || {});
        all.push({
          index: all.length + 1, id, desc: (a.desc || '').trim(),
          create_time: a.create_time, duration_ms: v.duration || a.duration,
          width: v.width, height: v.height, play_url: play.url || null,
          bitrate: play.bitrate || null,
          cover: (a.video && a.video.cover && a.video.cover.url_list) ? a.video.cover.url_list[0] : null,
          author: (a.author && a.author.nickname) || null,
          mix_id: MIX
        });
      }
      console.log('page', page, 'got', j.list.length, 'added', added, 'total', all.length);
      if (!j.list.length) break;
      hasMore = !!j.has_more; cursor = j.cursor; page++;
      await sleep(400);
    }
  }
  fs.writeFileSync(path.join(WORK, 'collection_full.json'), JSON.stringify(all, null, 2), 'utf8');
  console.log('DONE total', all.length, 'mixes', MIXES.length);
  c.ws.close();
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
