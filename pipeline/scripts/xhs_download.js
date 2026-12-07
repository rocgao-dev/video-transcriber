// 小红书视频下载（正式版，2026-12-07 实测验证）
// 结构：note.video.media.stream = {EF4:[{masterUrl}], EF5:[{backupUrls}], ...}  EF4=HD 优先
// 流程：自动探测有 web_session 的 CDP 端口 → 导出 cookie → 新临时标签页打开笔记取 URL → curl 下载
// 复用抖音 v5 的 .part 原子落盘 / ftyp 校验 / 音轨校验 / 失败重试
// 环境变量：CDP_PORT(可指定，否则自动探测) / WORK_DIR / PY / CURL / START / LIMIT / FORCE / REFERER
const fs = require('fs');
const path = require('path');
const { spawn, spawnSync } = require('child_process');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const WORK = process.env.WORK_DIR || path.join(__dirname, '..', 'work');
const PY = process.env.PY || 'python';
const CURL = process.env.CURL || 'curl';
const VIDEO_DIR = path.join(WORK, 'videos');
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

class CDP {
  constructor(ws){this.ws=ws;this.id=0;this.p=new Map()}
  static async c(u,timeout=20000){const ws=new WebSocket(u);await new Promise((o,b)=>{ws.onopen=o;ws.onerror=b});const x=new CDP(ws);ws.onmessage=e=>{const m=JSON.parse(e.data);if(m.id&&x.p.has(m.id)){const q=x.p.get(m.id);x.p.delete(m.id);m.error?q.reject(new Error(JSON.stringify(m.error).slice(0,150))):q.resolve(m.result)}};x._t=timeout;return x}
  send(m,p={}){const i=++this.id;return new Promise((r,j)=>{this.p.set(i,{resolve:r,reject:j});this.ws.send(JSON.stringify({id:i,method:m,params:p}));setTimeout(()=>{if(this.p.has(i)){this.p.delete(i);j(new Error('timeout '+m))}},this._t||20000)})}
  async e(x){const r=await this.send('Runtime.evaluate',{expression:x,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw new Error(JSON.stringify(r.exceptionDetails).slice(0,200));return r.result.value}
  close(){try{this.ws.close()}catch(e){}}
}
async function listTabs(port){try{return await(await fetch(`http://127.0.0.1:${port}/json/list`,{signal:AbortSignal.timeout(2000)})).json()}catch(e){return null}}
// 自动探测哪个 CDP 端口有小红书 web_session cookie
async function findPort(){
  const specified=process.env.CDP_PORT;
  const candidates=specified?[specified]:['9223','9222','9224','9333'];
  for(const port of candidates){
    const tabs=await listTabs(port);
    if(!tabs||!tabs.length)continue;
    const t=tabs.find(x=>x.type==='page')||tabs[0];
    let c;
    try{
      c=await CDP.c(t.webSocketDebuggerUrl,12000);
      await c.send('Network.enable');
      const ck=await c.send('Network.getAllCookies');
      const xhs=(ck.cookies||[]).filter(x=>(x.domain||'').includes('xiaohongshu'));
      const has=xhs.some(x=>x.name==='web_session');
      c.close();
      if(has){console.log('使用 CDP 端口',port,'（已登录小红书）');return {port,cookie:xhs.map(x=>`${x.name}=${x.value}`).join('; ')}}
    }catch(e){if(c)try{c.close()}catch(_){}}
  }
  throw new Error('未找到已登录小红书的 CDP 端口。请先在某个 Chrome profile 里扫码登录小红书。');
}
async function newTab(port){const t=await(await fetch(`http://127.0.0.1:${port}/json/new?about:blank`,{method:'PUT'})).json();return t}
async function closeTab(port,id){try{await fetch(`http://127.0.0.1:${port}/json/close/${id}`)}catch(e){}}
const URL_EXPR=`(function(){
  try{
    var st=window.__INITIAL_STATE__;var ndm=(st&&st.note&&st.note.noteDetailMap)||{};
    var n=null;for(var k in ndm){if(!k)continue;var v=ndm[k];var nn=(v&&v.note)||v;if(nn&&nn.video){n=nn;break}}
    if(!n)return JSON.stringify({ok:false,why:'no video note'});
    var stream=(n.video.media&&n.video.media.stream)||{};var urls=[];
    var order=['EF4','EF5','EF6','EF7'];
    for(var i=0;i<order.length;i++){var arr=stream[order[i]];if(!arr||!arr.length)continue;
      var s=arr[0];if(s&&s.masterUrl)urls.push(s.masterUrl);
      if(s&&s.backupUrls)for(var j=0;j<s.backupUrls.length;j++)urls.push(s.backupUrls[j]);
    }
    for(var code in stream){if(order.indexOf(code)>=0)continue;var arr=stream[code];if(!arr||!arr.length)continue;
      var s=arr[0];if(s&&s.masterUrl)urls.push(s.masterUrl);
      if(s&&s.backupUrls)for(var j=0;j<s.backupUrls.length;j++)urls.push(s.backupUrls[j]);
    }
    return JSON.stringify({ok:urls.length>0,urls:urls,title:(n.title||'').slice(0,40)});
  }catch(e){return JSON.stringify({ok:false,why:String(e)})}
})()`;
async function getUrl(port,noteUrl){
  const tab=await newTab(port);let url=null;
  try{
    const c=await CDP.c(tab.webSocketDebuggerUrl);
    await c.send('Page.enable');
    await c.send('Page.navigate',{url:noteUrl});
    await sleep(8000);
    let r={ok:false};
    for(let k=0;k<4;k++){try{r=JSON.parse(await c.e(URL_EXPR))}catch(e){r={ok:false,why:e.message}}if(r.ok)break;await sleep(3000)}
    if(process.env.DEBUG==='1')console.log('  [debug] getUrl',String(noteUrl).slice(0,120),'→',JSON.stringify({ok:r.ok,why:r.why,n:(r.urls||[]).length,title:r.title}));
    url=r.ok?r.urls:null;c.close();
  }catch(e){}
  await closeTab(port,tab.id);
  return url;
}
function validMp4(p){
  try{if(!fs.existsSync(p)||fs.statSync(p).size<=100000)return false;
    const fd=fs.openSync(p,'r');const b=Buffer.alloc(12);fs.readSync(fd,b,0,12,0);fs.closeSync(fd);
    return b.slice(4,8).toString()==='ftyp'}catch(e){return false}
}
function hasAudioCandidate(p){try{return spawnSync(p,['-c','import av'],{windowsHide:true}).status===0}catch(e){return false}}
// 音轨校验需要一个带 PyAV 的 Python；找不到就跳校验（只靠 ftyp+体积），避免误判全部失败
let PY_RESOLVED;
function pickPy(){
  if(PY_RESOLVED!==undefined)return PY_RESOLVED;
  if(PY&&PY!=='python'&&hasAudioCandidate(PY)){PY_RESOLVED=PY;return PY_RESOLVED}
  for(const p of [process.env.PY,process.env.VTPY,'python','python3']){
    if(p&&hasAudioCandidate(p)){PY_RESOLVED=p;return PY_RESOLVED}
  }
  console.log('  ! 未找到带 PyAV 的 Python，跳过音轨校验');
  PY_RESOLVED=null;return PY_RESOLVED;
}
// .part 后缀会让 ffmpeg 猜不出容器格式（曾导致「全部无音轨」的假失败），显式指定 mp4；
// 仍失败就复制成 .probe.mp4 再探一次。返回 0 通过 / 3 无音轨 / 4 打不开。
const AUDIO_CHK=[
  'import sys, shutil, os',
  'try:',
  '    import av',
  'except Exception:',
  '    sys.exit(0)',
  'p = sys.argv[1]',
  'try:',
  '    c = av.open(p, format="mp4"); t = [s.type for s in c.streams]; c.close()',
  'except Exception:',
  '    tmp = p + ".probe.mp4"',
  '    shutil.copyfile(p, tmp)',
  '    try:',
  '        c = av.open(tmp); t = [s.type for s in c.streams]; c.close()',
  '    except Exception:',
  '        sys.exit(4)',
  '    finally:',
  '        try: os.remove(tmp)',
  '        except Exception: pass',
  'sys.exit(0 if "audio" in t else 3)',
].join('\n');
function probeAudio(p){
  const py=pickPy(); if(!py)return 0;   // 没 PyAV → 放行
  try{const r=spawnSync(py,['-c',AUDIO_CHK,p],{windowsHide:true,encoding:'utf8'});return r.status===null?-1:r.status}catch(e){return -1}
}
function hasAudio(p){
  const c=probeAudio(p);
  return c===0||(c!==3&&c!==4);          // 3/4 才是真问题，其它码视作环境异常放行
}
function curlDl(url,out,cookie){
  return new Promise(res=>{const p=spawn(CURL,['-sL','--retry','2','--max-time','900','-A',UA,'-b',cookie,'-e','https://www.xiaohongshu.com/','-o',out,url],{windowsHide:true});p.on('close',code=>res(code===0))});
}
async function noteUrl(m){
  const su=String(m.source_url||'');
  // 只有「具体笔记页」的 source_url 才能直接用；主页链接要按 id+token 重建
  if(/xiaohongshu\.com\/(explore|discovery\/item)\//.test(su))return su;
  const tok=m.xsec_token||m.token||'';
  return `https://www.xiaohongshu.com/explore/${m.id}?xsec_token=${encodeURIComponent(tok)}&xsec_source=pc_feed`;
}
(async()=>{
  fs.mkdirSync(VIDEO_DIR,{recursive:true});
  const meta=JSON.parse(fs.readFileSync(path.join(WORK,'collection_full.json'),'utf8'));
  if(!Array.isArray(meta)||!meta.length){console.error('FAIL collection_full.json 为空');process.exit(1)}
  const {port,cookie}=await findPort();
  const start=parseInt(process.env.START||'0',10),limit=parseInt(process.env.LIMIT||'999',10),force=process.env.FORCE==='1';
  const end=Math.min(start+limit,meta.length);
  let okN=0,skipN=0;const failed=[];
  for(let i=start;i<end;i++){
    const m=meta[i];
    const out=path.join(VIDEO_DIR,`${String(i+1).padStart(3,'0')}_${m.id}.mp4`);
    if(!force&&validMp4(out)){console.log(i+1,'skip exists');skipN++;continue}
    if(m.has_video===false||m.hasVideo===false){console.log(i+1,'SKIP 图文');skipN++;continue}
    const nu=await noteUrl(m);const part=out+'.part';let done=false;
    for(let attempt=1;attempt<=2&&!done;attempt++){
      const urls=await getUrl(port,nu);
      if(!urls){console.log(i+1,m.id,'NO URL (attempt'+attempt+')');await sleep(2000);continue}
      for(const u of urls.slice(0,3)){
        const r=await curlDl(u,part,cookie);
        if(r&&validMp4(part)&&hasAudio(part)){fs.renameSync(part,out);done=true;break}
      }
      try{if(fs.existsSync(part))fs.unlinkSync(part)}catch(e){}
    }
    if(done){okN++;console.log(i+1,m.id,'OK',(fs.statSync(out).size/1048576).toFixed(1)+'MB',(m.title||m.desc||'').slice(0,22))}
    else{console.log(i+1,m.id,'FAIL');failed.push(i+1)}
  }
  console.log(`BATCH DONE 下载${okN} 跳过${skipN} 失败${failed.length}`+(failed.length?' → '+failed.join(','):''));
})().catch(e=>{console.error('FAIL',e.message);process.exit(1)});
