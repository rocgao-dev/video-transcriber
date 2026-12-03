// 下载视频（CDP 拦详情取地址 + curl 多码率回退 + ftyp/音轨校验）。参数来自环境变量。
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const PORT = process.env.CDP_PORT || '9222';
const WORK = process.env.WORK_DIR || __dirname;
const PY = process.env.PY || 'python';
const CURL = process.env.CURL || 'curl';
const REFERER = process.env.REFERER || 'https://www.douyin.com/';
const VIDEO_DIR = path.join(WORK, 'videos');

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = []; }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
    const c = new CDP(ws);
    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.id && c.pending.has(m.id)) { const p = c.pending.get(m.id); c.pending.delete(m.id); m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result); }
      else if (m.method) c.handlers.forEach(h => h(m));
    };
    return c;
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout')); } }, 30000);
    });
  }
}
function curlDownload(url, out) {
  return new Promise((resolve, reject) => {
    const p = spawn(CURL, ['-sL', '--retry', '3', '--max-time', '900', '-e', REFERER, '-A', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36', '-o', out, url], { windowsHide: true });
    let err = '';
    p.stderr.on('data', d => err += d.toString());
    p.on('close', code => code === 0 ? resolve() : reject(new Error('curl ' + code + ' ' + err.slice(-100))));
  });
}
(async () => {
  fs.mkdirSync(VIDEO_DIR, { recursive: true });
  const meta = JSON.parse(fs.readFileSync(path.join(WORK, 'collection_full.json'), 'utf8'));
  const urlsFile = path.join(WORK, 'download_urls.json');
  let urls = fs.existsSync(urlsFile) ? JSON.parse(fs.readFileSync(urlsFile, 'utf8')) : {};
  const start = parseInt(process.env.START || '0', 10);
  const limit = parseInt(process.env.LIMIT || '5', 10);
  const end = Math.min(start + limit, meta.length);

  const tabs = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
  const tab = tabs.find(t => t.url.includes('douyin.com')) || tabs.find(t => t.type === 'page') || tabs[0];
  if (!tab) { console.error('FAIL 无可用 CDP 标签页'); process.exit(1); }
  const c = await CDP.connect(tab.webSocketDebuggerUrl);
  await c.send('Network.enable'); await c.send('Page.enable');

  for (let i = start; i < end; i++) {
    const m = meta[i];
    const out = path.join(VIDEO_DIR, `${String(i + 1).padStart(3, '0')}_${m.id}.mp4`);
    if (fs.existsSync(out) && fs.statSync(out).size > 100000) { console.log(i + 1, 'skip exists'); continue; }
    let captured = null;
    c.handlers.length = 0;
    c.handlers.push(async msg => {
      if (msg.method !== 'Network.responseReceived') return;
      const u = msg.params.response.url;
      if (!u.includes('/aweme/v1/web/aweme/detail/')) return;
      try {
        const r = await c.send('Network.getResponseBody', { requestId: msg.params.requestId });
        const j = JSON.parse(r.body); const d = j.aweme_detail || {};
        if (d.aweme_id !== m.id) return;
        const v = d.video || {}; const brs = v.bit_rate || [];
        captured = { d: ((v.download_addr || {}).url_list || [])[0] || null,
          alts: brs.map(b => ((b.play_addr || {}).url_list || [])[0]).filter(Boolean) };
      } catch (e) { }
    });
    await c.send('Page.navigate', { url: `https://www.douyin.com/video/${m.id}` });
    for (let w = 0; w < 25 && !captured; w++) await sleep(400);
    if (!captured) { console.log(i + 1, m.id, 'NO URL'); continue; }
    urls[m.id] = captured.d || (captured.alts[0] || '');
    fs.writeFileSync(urlsFile, JSON.stringify(urls, null, 2), 'utf8');
    try {
      let ok = false;
      const candidates = [captured.d, ...captured.alts].filter(Boolean);
      for (const u of candidates) {
        try {
          await curlDownload(u, out);
          const fd = fs.openSync(out, 'r'); const b = Buffer.alloc(12); fs.readSync(fd, b, 0, 12, 0); fs.closeSync(fd);
          if (b.slice(4, 8).toString() !== 'ftyp' || fs.statSync(out).size <= 100000) continue;
          const chk = spawn(PY, ['-c', "import av,sys; p=sys.argv[1]; c=av.open(p); t=[s.type for s in c.streams]; c.close(); sys.exit(0 if 'audio' in t else 1)", out], { windowsHide: true });
          const hasAudio = await new Promise(res => chk.on('close', code => res(code === 0)));
          if (hasAudio) { ok = true; break; }
          console.log(i + 1, 'no audio, try next');
        } catch (e) { }
      }
      if (!ok) throw new Error('all urls failed');
      const sz = fs.statSync(out).size;
      console.log(i + 1, m.id, 'OK', (sz / 1048576).toFixed(1) + 'MB');
    } catch (e) { console.log(i + 1, 'DL FAIL', e.message); }
  }
  console.log('BATCH DONE');
  c.ws.close();
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
