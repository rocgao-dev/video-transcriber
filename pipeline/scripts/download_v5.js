// v6：每批新开独立标签页取地址，避免复用「开了很久已卡死」的旧页面
// 背景：抖音视频页跑久了渲染进程主线程会被播放器/风控脚本占死，Runtime.evaluate 全部超时，
//       旧版复用同一个 douyin tab → 每条都取不到地址 → 全部 FAIL 且看不出原因。
// 特性：页面健康探测（超时即重建）、.part 原子落盘、多清晰度兜底、失败重试一轮、跳过已存在文件
// 环境变量沿用 v5：CDP_PORT / WORK_DIR / PY / CURL / REFERER / START / LIMIT / FORCE
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const PORT = process.env.CDP_PORT || '9222';
const WORK = process.env.WORK_DIR || path.join(__dirname, '..', 'work');
const PY = process.env.PY || 'python';
const CURL = process.env.CURL || 'curl';
const REFERER = process.env.REFERER || 'https://www.douyin.com/';
const VIDEO_DIR = path.join(WORK, 'videos');

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((ok, bad) => {
      ws.onopen = ok;
      ws.onerror = () => bad(new Error('ws error'));
      setTimeout(() => bad(new Error('ws open timeout')), 8000);
    });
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
  send(method, params = {}, tmo = 30000) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout ' + method)); } }, tmo);
    });
  }
  async eval(expr, tmo = 30000) {
    const r = await this.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }, tmo);
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
    return r.result.value;
  }
  close() { try { this.ws.close(); } catch (e) { } }
}

function curlDownload(url, out) {
  return new Promise((resolve, reject) => {
    // speed-time/speed-limit：卡在几 MB 不动时 30 秒内自动放弃，别干等 --max-time
    const p = spawn(CURL, ['-sL', '--retry', '1', '--connect-timeout', '15',
      '--speed-time', '30', '--speed-limit', '51200', '--max-time', '300', '-e', REFERER,
      '-A', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36', '-o', out, url], { windowsHide: true });
    const t0 = Date.now();
    p.on('close', code => {
      if (code === 0) return resolve();
      reject(new Error('curl ' + code + ' ' + Math.round((Date.now() - t0) / 1000) + 's'));
    });
  });
}

// .part 后缀会让 ffmpeg/av 猜不出容器格式（曾导致「全部无音轨」的假失败），
// 所以显式指定 mp4 demuxer；再不行就复制成真正的 .mp4 后缀再探一次。
const AUDIO_CHK = [
  'import sys, shutil, os',
  'try:',
  '    import av',
  'except Exception:',
  '    sys.exit(0)',            // 没有 PyAV 就跳过音轨校验
  'p = sys.argv[1]',
  'try:',
  '    c = av.open(p, format="mp4"); t = [s.type for s in c.streams]; c.close()',
  'except Exception:',
  '    tmp = p + ".probe.mp4"',
  '    shutil.copyfile(p, tmp)',
  '    try:',
  '        c = av.open(tmp); t = [s.type for s in c.streams]; c.close()',
  '    except Exception:',
  '        sys.exit(4)',        // 文件打不开（没下完/被拦截）
  '    finally:',
  '        try: os.remove(tmp)',
  '        except Exception: pass',
  'sys.exit(0 if "audio" in t else 3)',   // 3 = 纯视频流，没音轨
].join('\n');

function probeAudio(p) {
  return new Promise(res => {
    const chk = spawn(PY, ['-c', AUDIO_CHK, p], { windowsHide: true });
    chk.on('close', code => res(code));       // 0 通过 / 3 无音轨 / 4 打不开 / 其它 视为通过
  });
}

function validMp4(p) {
  try {
    if (!fs.existsSync(p) || fs.statSync(p).size <= 100000) return false;
    const fd = fs.openSync(p, 'r'); const b = Buffer.alloc(12); fs.readSync(fd, b, 0, 12, 0); fs.closeSync(fd);
    return b.slice(4, 8).toString() === 'ftyp';
  } catch (e) { return false; }
}

// ---- 页面上下文：只在「真正加载了抖音前端脚本」的页面里 fetch，才带得上 a_bogus 签名 ----
const URL_EXPR = id => `(async()=>{
  const u = new URL('https://www.douyin.com/aweme/v1/web/aweme/detail/');
  const q = {device_platform:'webapp',aid:'6383',channel:'channel_pc_web',aweme_id:'${id}',
    update_version_code:'170400',pc_client_type:'1',pc_libra_divert:'Windows',version_code:'170400',version_name:'17.4.0'};
  Object.entries(q).forEach(([k,v])=>u.searchParams.set(k,v));
  const r = await fetch(u.toString(), {headers:{referer:location.href}, credentials:'include'});
  const t = await r.text();
  let j = null; try { j = JSON.parse(t); } catch (e) {}
  const d = (j && j.aweme_detail) || {}; const v = d.video || {};
  const brs = v.bit_rate || [];
  const play = ((v.play_addr||{}).url_list||[]);
  const dl = ((v.download_addr||{}).url_list||[]);
  const alts = brs.map(b => ((b.play_addr||{}).url_list||[])[0]).filter(Boolean);
  return JSON.stringify({ok: !!d.aweme_id, status: r.status, urls: [...play, ...dl, ...alts],
    hint: d.aweme_id ? '' : String(t).slice(0, 120)});
})()`;

async function closeTab(tabId) {
  try { await fetch(`http://127.0.0.1:${PORT}/json/close/${tabId}`); } catch (e) { }
}

// 新开一个抖音视频页当「取址工作台」：地址用当前批第一条，页面脚本就绪后返回
async function openWorkTab(sampleId) {
  const nav = sampleId ? `https://www.douyin.com/video/${sampleId}` : 'https://www.douyin.com/';
  const tab = await (await fetch(`http://127.0.0.1:${PORT}/json/new?` + encodeURIComponent(nav), { method: 'PUT' })).json();
  if (!tab || !tab.webSocketDebuggerUrl) throw new Error('新标签页创建失败');
  const c = await CDP.connect(tab.webSocketDebuggerUrl);
  // 等页面脚本就绪（签名能力来自页面里的 webmssdk，必须等它跑起来）
  for (let i = 0; i < 24; i++) {
    await sleep(500);
    try { if (await c.eval('document.readyState', 3000) === 'complete') break; } catch (e) { }
  }
  await sleep(1500);
  return { tabId: tab.id, c };
}

async function alive(ctx) {
  try { await ctx.c.eval('1', 3000); return true; } catch (e) { return false; }
}

async function dropCtx(ctx) {
  if (!ctx) return;
  try { ctx.c.close(); } catch (e) { }
  await closeTab(ctx.tabId);
}

async function fetchUrls(ctx, id) {
  const raw = await ctx.c.eval(URL_EXPR(id), 15000);
  return JSON.parse(raw);
}

// 返回 {ok, reason}
async function downloadOne(ctx, m, out) {
  const part = out + '.part';
  let reason = '';
  for (let attempt = 1; attempt <= 2; attempt++) {
    let res;
    try { res = await fetchUrls(ctx, m.id); }
    catch (e) { reason = '取址超时/页面无响应'; if (attempt === 1) await sleep(1000); continue; }
    if (!res.ok || !res.urls.length) {
      reason = `接口 ${res.status || '?'} 无地址${res.hint ? '：' + res.hint : ''}`;
      if (attempt === 1) await sleep(1500);
      continue;
    }
    for (const u of res.urls) {
      try {
        await curlDownload(u, part);
        const sz = fs.existsSync(part) ? fs.statSync(part).size : -1;
        const okFtyp = validMp4(part);
        const acode = okFtyp ? await probeAudio(part) : -1;
        const okAudio = acode === 0 || (acode !== 3 && acode !== 4);   // 其它码=环境问题，放行
        if (process.env.DEBUG_DL === '1') {
          console.error(`   [dl] ${sz}B ftyp=${okFtyp} audio=${acode} ${u.slice(0, 80)}`);
        }
        if (okFtyp && okAudio) {
          fs.renameSync(part, out);   // 原子替换，成功才落盘
          return { ok: true };
        }
        reason = acode === 3 ? '无音轨（纯视频流）'
          : acode === 4 ? '文件打不开（未下完/被拦截）'
            : (okFtyp ? '音轨校验异常' : '文件头不是 mp4（疑似被拦截/未下完）');
      } catch (e) { reason = reason || ('curl 失败 ' + e.message); }
    }
    try { if (fs.existsSync(part)) fs.unlinkSync(part); } catch (e) { }
    if (attempt === 1) await sleep(2000);
  }
  return { ok: false, reason: reason || '未知原因' };
}

(async () => {
  fs.mkdirSync(VIDEO_DIR, { recursive: true });
  const meta = JSON.parse(fs.readFileSync(path.join(WORK, 'collection_full.json'), 'utf8'));
  if (!Array.isArray(meta) || !meta.length) { console.error('FAIL: collection_full.json 为空，先跑解析抓列表'); process.exit(1); }

  const start = parseInt(process.env.START || '0', 10);
  const limit = parseInt(process.env.LIMIT || '5', 10);
  const force = process.env.FORCE === '1';
  const end = Math.min(start + limit, meta.length);

  let okN = 0, skipN = 0; const failed = [];
  let ctx = null;
  try {
    for (let i = start; i < end; i++) {
      const m = meta[i];
      const out = path.join(VIDEO_DIR, `${String(i + 1).padStart(3, '0')}_${m.id}.mp4`);
      if (!force && validMp4(out) && fs.statSync(out).size > 100000) { console.log(i + 1, 'skip exists'); skipN++; continue; }

      // 工作台页面卡死就换一个新的（这是上一版全部 FAIL 的根因）
      if (!ctx || !(await alive(ctx))) {
        if (ctx) { console.log('页面无响应，重建取址标签页…'); await dropCtx(ctx); }
        try { ctx = await openWorkTab(m.id); } catch (e) { ctx = null; }
        if (!ctx) { console.log(i + 1, m.id, 'FAIL', '无法创建取址页面'); failed.push(i); continue; }
      }

      try {
        const r = await downloadOne(ctx, m, out);
        if (r.ok) { okN++; console.log(i + 1, m.id, 'OK', (fs.statSync(out).size / 1048576).toFixed(1) + 'MB', (m.desc || '').slice(0, 25)); }
        else { console.log(i + 1, m.id, 'FAIL', r.reason); failed.push(i); }
      } catch (e) { console.log(i + 1, m.id, 'ERR', e.message); failed.push(i); }
    }
  } finally {
    await dropCtx(ctx);
  }

  console.log(`BATCH DONE 新下载 ${okN} / 跳过 ${skipN} / 失败 ${failed.length}` + (failed.length ? ' → 第 ' + failed.map(i => i + 1).join(',') + ' 集' : ''));
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
