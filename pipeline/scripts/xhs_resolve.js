// 小红书：分享链接/笔记ID/博主主页 → 清单（collection_full.json）
// 支持：xhslink.com 短链、/explore/{id}、/discovery/item/{id}（带 xsec_token）、
//       /user/profile/{uid}（博主主页，滚动加载后取全部视频笔记——小红书没有抖音那种公开合集API）
// 在浏览器页面上下文读取 __INITIAL_STATE__（结构无关递归搜索，兼容改版）
// 环境变量：NOTE_URLS（逗号分隔，必填） / CDP_PORT / WORK_DIR / REFERER / MAX_SCROLL
const fs = require('fs');
const path = require('path');
const sleep = ms => new Promise(r => setTimeout(r, ms));
let PORT = process.env.CDP_PORT || '';
async function listTabs(p){try{return await(await fetch(`http://127.0.0.1:${p}/json/list`,{signal:AbortSignal.timeout(2000)})).json()}catch(e){return null}}
// 自动探测有小红书 web_session 的 CDP 端口（登录态所在实例）
async function detectPort(){
  if(PORT)return PORT;
  for(const p of ['9223','9222','9224','9333']){
    const tabs=await listTabs(p);if(!tabs||!tabs.length)continue;
    const t=tabs.find(x=>x.type==='page')||tabs[0];let c;
    try{
      const ws=new WebSocket(t.webSocketDebuggerUrl);
      await new Promise((o,b)=>{ws.onopen=o;ws.onerror=b;setTimeout(()=>b(new Error('to')),8000)});
      let id=0;const pend=new Map();
      ws.onmessage=ev=>{const m=JSON.parse(ev.data);if(m.id&&pend.has(m.id)){pend.get(m.id)(m.result);pend.delete(m.id)}};
      const send=(method,params={})=>new Promise(r=>{const i=++id;pend.set(i,r);ws.send(JSON.stringify({id:i,method,params}))});
      await send('Network.enable');
      const ck=await send('Network.getAllCookies');
      const has=(ck.cookies||[]).some(x=>(x.domain||'').includes('xiaohongshu')&&x.name==='web_session');
      ws.close();
      if(has){PORT=p;console.log('使用 CDP 端口',p,'（已登录小红书）');return p}
    }catch(e){}
  }
  PORT='9222';return PORT;
}
const WORK = process.env.WORK_DIR || path.join(__dirname, '..', 'work');
const REFERER = process.env.REFERER || 'https://www.xiaohongshu.com/';
const REAL_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
const RAW = (process.env.NOTE_URLS || '').trim();
if (!RAW) { console.error('FAIL 缺少 NOTE_URLS'); process.exit(1); }
const URLS = RAW.split(/[\n,]+/).map(s => s.trim()).filter(Boolean);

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
        m.error ? p.reject(new Error(JSON.stringify(m.error).slice(0, 200))) : p.resolve(m.result);
      }
    };
    return c;
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout ' + method)); } }, 30000);
    });
  }
  async ev(expr) {
    const r = await this.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 250));
    return r.result.value;
  }
}

// 递归找 note 对象：结构无关，兼容 __INITIAL_STATE__ / __NEXT_DATA__ / __NUXT__
// 返回 {noteId, type, title, desc, video, xsecToken}
const EXTRACT = `(function(){
  const roots = ['__INITIAL_STATE__','__NEXT_DATA__','__NUXT__'].map(k=>window[k]).filter(Boolean);
  const seen=new Set(), notes=[];
  function add(id,n,token){
    if(!id||seen.has(id))return;
    id=String(id);
    if(!/^[0-9a-fA-F]{24}$/.test(id))return; // 小红书笔记ID固定24位十六进制，过滤 Vue 响应式噪音key
    seen.add(id);
    const v=n.video||{};
    notes.push({id:String(id), type:n.type, title:n.title||n.displayTitle||'', desc:(n.desc||'').slice(0,200),
      hasVideo: !!v || n.type==='video' || (n.media&&n.media.stream), video: v,
      token:token||'', author:(n.user&&n.user.nickname)||(n.author&&n.author.nickname)||'',
      duration: v.duration||n.duration||null});
  }
  // 路径0：博主主页 st.user.notes（Vue ref 数组，可能嵌套子数组，需解包拍平）
  for(const r of roots){
    try{
      const up=(r&&r.user)||{};
      const unw=v=>(v&&typeof v==='object'&&('_value' in v))?v._value:v;
      let arr=unw(up.notes);
      if(!Array.isArray(arr))continue;
      const flat=[];
      for(const x of arr){const v=unw(x);if(Array.isArray(v))for(const y of v)flat.push(y);else flat.push(x)}
      for(const it0 of flat){
        const it=unw(it0)||{};const nc=it.noteCard||it.note||{};
        add(it.id||nc.noteId||nc.id,nc,it.xsecToken||nc.xsecToken||'');
      }
    }catch(e){}
  }
  // 路径1：feed 列表（首页/博主主页）—— feed.feeds._value[].noteCard + xsecToken
  for(const r of roots){
    try{
      const feed=(r&&r.feed)||{};
      let arr=feed.feeds; if(arr&&arr._value)arr=arr._value;
      if(Array.isArray(arr))for(const it of arr){
        const nc=it.noteCard||it.note||{};const id=it.id||nc.noteId||nc.id;
        add(id,nc,it.xsecToken||'');
      }
    }catch(e){}
  }
  // 路径2：详情页 noteDetailMap
  function walk(o, d){
    if(!o||typeof o!=='object'||d>10||notes.length>200)return;
    try{
      if(d<=6&&o.noteDetailMap&&typeof o.noteDetailMap==='object'){
        for(const k of Object.keys(o.noteDetailMap)){
          const e=o.noteDetailMap[k];const n=(e&&e.note)||e;
          if(n&&(n.noteId||n.note_id||k))add(n.noteId||n.note_id||k,n,'');
        }
      }
    }catch(e){}
    for(const k of Object.keys(o)){try{walk(o[k],d+1)}catch(e){}}
  }
  for(const r of roots)walk(r,0);
  const q=new URLSearchParams(location.search);
  const urlToken=q.get('xsec_token')||q.get('xsecToken')||'';
  if(urlToken)for(const n of notes)if(!n.token)n.token=urlToken;
  return JSON.stringify({href:location.href, title:document.title, xsecToken:urlToken, notes});
})()`;

function getTab() {
  return (async () => {
    const tabs = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
    let tab = tabs.find(t => t.type === 'page' && t.url.includes('xiaohongshu.com'));
    if (!tab) {
      tab = await (await fetch(`http://127.0.0.1:${PORT}/json/new?` + encodeURIComponent('https://www.xiaohongshu.com/'), { method: 'PUT' })).json();
      await sleep(4000);
    }
    return tab;
  })();
}

(async () => {
  fs.mkdirSync(WORK, { recursive: true });
  await detectPort();
  const tab = await getTab();
  const c = await CDP.connect(tab.webSocketDebuggerUrl);
  try { await c.send('Network.enable'); await c.send('Network.setUserAgentOverride', { userAgent: REAL_UA, acceptLanguage: 'zh-CN,zh;q=0.9' }); } catch (e) {}
  await c.send('Page.enable');

  const all = [], seen = new Set();
  const MAX_SCROLL = parseInt(process.env.MAX_SCROLL || '40', 10);
  // 主页滚动加载：统计已加载笔记数（解包 Vue ref + 拍平嵌套）
  const COUNT_EXPR = `(function(){try{var s=window.__INITIAL_STATE__;var u=function(v){return (v&&typeof v==='object'&&('_value' in v))?v._value:v};
    var a=u((s&&s.user&&s.user.notes)||[]);if(!Array.isArray(a))return 0;
    var t=0;a.forEach(function(x){var v=u(x);t+=Array.isArray(v)?v.length:1});return t}catch(e){return 0}})()`;

  for (const raw of URLS) {
    const url = raw.startsWith('http') ? raw : 'https://www.xiaohongshu.com/explore/' + raw;
    const isProfile = /\/user\/profile\//.test(url);
    console.log('打开:', (isProfile ? '[主页] ' : '') + url.slice(0, 110));
    await c.send('Page.navigate', { url });
    let j = null;
    if (isProfile) {
      // 首屏 → 反复滚动直到笔记数连续 3 轮不增（或到上限）
      let last = -1, stable = 0;
      for (let round = 0; round < MAX_SCROLL; round++) {
        await sleep(1800);
        let n = 0;
        try { n = await c.ev(COUNT_EXPR); } catch (e) { n = 0; }
        const t = await c.ev('document.title').catch(() => '');
        if (t.includes('安全限制') || t.includes('页面不见')) { console.log('  ! 页面被风控/失效:', t.slice(0, 30)); break; }
        if (n === last) { stable++; if (stable >= 3) break; } else { stable = 0; last = n; }
        await c.ev('window.scrollBy(0, 2200); "ok"').catch(() => {});
      }
      console.log('  滚动结束，已加载笔记数:', last);
      try { j = JSON.parse(await c.ev(EXTRACT)); } catch (e) { j = null; }
    } else {
      for (let i = 0; i < 25; i++) {
        await sleep(1000);
        try { j = JSON.parse(await c.ev(EXTRACT)); } catch (e) { continue; }
        if (j.notes && j.notes.length) break;
        const t = await c.ev('document.title').catch(() => '');
        if (i > 8 && (t.includes('安全限制') || t.includes('页面不见') || t.includes('登录'))) break;
      }
    }
    if (!j || !j.notes || !j.notes.length) {
      console.log('  ! 未取到笔记数据（可能被风控或 token 失效）:', j ? j.title : 'no data');
      continue;
    }
    const vids = j.notes.filter(n => n.hasVideo);
    console.log(`  页面 ${j.notes.length} 条笔记 / ${vids.length} 条视频 | token=${j.xsecToken ? '有' : '无'}`);
    for (const n of (vids.length ? vids : j.notes)) {
      if (seen.has(n.id)) continue;
      seen.add(n.id);
      all.push({ index: all.length + 1, id: n.id, desc: n.title || n.desc || ('笔记' + n.id),
        title: n.title, author: n.author, duration_ms: n.duration,
        has_video: n.hasVideo, token: n.token || j.xsecToken, xsec_token: n.token || j.xsecToken,
        source_url: url });
    }
  }

  if (!all.length) {
    console.error('FAIL 没有解析到任何笔记。常见原因：token 过期 / 浏览器被风控 / 需要登录小红书');
    process.exit(3);
  }
  fs.writeFileSync(path.join(WORK, 'collection_full.json'), JSON.stringify(all, null, 2), 'utf8');
  fs.writeFileSync(path.join(WORK, 'xhs_source.json'), JSON.stringify({ urls: URLS, count: all.length }, null, 2), 'utf8');
  console.log('DONE total', all.length, 'video', all.filter(x => x.has_video).length);
  c.ws.close();
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
