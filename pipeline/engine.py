# -*- coding: utf-8 -*-
"""通用视频/合集加工流水线引擎。

核心链路（全部可单独运行，也可串联）：
    1 source     解析来源：分享链接 → 清单；或直接扫描本地视频目录
    2 download   下载媒体（本地源自动跳过；已存在文件自动跳过）
    3 transcribe 提取文案（复用上层 faster-whisper 引擎，断点续跑）
    4 polish     精校（按词表保守替换，原始稿不覆盖）
    5 organize   整理归类（按序号区间/标题正则/关键词分组，出清单）
    6 generate   按需生成文件（语料汇编 / 写作提纲 / 清单）
    7 archive    按需归档到 Obsidian（默认 dry-run）

设计原则：
- 不写死任何具体语料：路径、分组、模板、归档目标全在 config/ 里。
- 每一步只依赖上一步的落盘产物，可中断、可重跑、可单步调试。
- 转写引擎 100% 复用上层 transcribe.py，本文件只管编排。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parent
TOOL_DIR = PIPELINE_DIR.parent
STATE_DIR = PIPELINE_DIR / "state"
CONFIG_DIR = PIPELINE_DIR / "config"
STATUS_FILE = STATE_DIR / "status.json"
LOG_FILE = STATE_DIR / "run.log"

sys.path.insert(0, str(TOOL_DIR))
import transcribe as vt  # noqa: E402

MEDIA_EXT = {".mp4", ".mov", ".mkv", ".flv", ".webm", ".avi", ".m4v",
             ".m4a", ".mp3", ".wav", ".aac", ".flac"}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

STEPS = [
    {"id": "source",     "name": "解析来源",   "online": True,
     "desc": "分享链接→清单；或扫描本地视频目录。单条视频与合集都支持"},
    {"id": "download",   "name": "下载媒体",   "online": True,
     "desc": "按清单补下缺失视频，自动跳过已存在；本地源直接跳过"},
    {"id": "transcribe", "name": "提取文案",   "online": False,
     "desc": "本地 faster-whisper 转写，繁体自动转简体，已有文案自动跳过"},
    {"id": "polish",     "name": "精校",       "online": False,
     "desc": "按词表做高置信替换，原始文案保留不动"},
    {"id": "organize",   "name": "整理归类",   "online": False,
     "desc": "按序号/标题/关键词分组，产出整理清单"},
    {"id": "generate",   "name": "生成文件",   "online": False,
     "desc": "按模板产出语料汇编 / 写作提纲 / 清单"},
    {"id": "archive",    "name": "归档 Obsidian", "online": False,
     "desc": "预览或写入知识库指定目录，校验双链"},
]

DEFAULT_CONFIG = {
    "task": {
        "name": "未命名任务",
        "source": {"kind": "url", "url": "", "local_dir": "",
                   "referer": "https://www.douyin.com/"},
        "paths": {"work_dir": "", "output_dir": ""},
    },
    "deps": {"python": "", "node": "", "chrome": "", "curl": "curl",
             "cdp_port": 9222, "model": "", "server_port": 8770},
    "download": {"batch": 20},
    "transcribe": {"model_size": "small", "language": "zh", "device": "cpu",
                   "compute_type": "int8", "beam_size": 1, "limit": 0,
                   "to_simplified": True},
    "polish": {"rules_file": "polish_rules.json"},
    "organize": {"rules_file": "organize.json"},
    "generate": {"rules_file": "generate.json"},
    "archive": {"enabled": False, "vault": "", "target": "", "dry_run": True,
                "tags": ["视频语料"], "trace": True},
}


# --------------------------------------------------------------------------- #
# 配置 / 状态 / 日志
# --------------------------------------------------------------------------- #
def _deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(name="config.json"):
    p = CONFIG_DIR / name
    data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    if name == "config.json":
        data = _deep_merge(DEFAULT_CONFIG, data)
    return data


def save_config(name, obj):
    (CONFIG_DIR / name).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def load_rule(name, fallback):
    p = CONFIG_DIR / name
    if not p.is_file():
        return fallback
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return fallback


class Emitter:
    """把日志同时写到内存列表、磁盘文件、状态快照。"""

    def __init__(self):
        self.lines = []

    def __call__(self, msg):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        self.lines.append(line)
        if len(self.lines) > 4000:
            del self.lines[:1000]
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        try:
            st = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            st["log"] = self.lines[-400:]
            STATUS_FILE.write_text(
                json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        print(line, flush=True)


def set_status(**kw):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        st = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    st.update(kw)
    st["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    STATUS_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def get_status():
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"running": False, "log": []}


def read_log_lines(limit=600):
    if not LOG_FILE.is_file():
        return []
    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-limit:]


# --------------------------------------------------------------------------- #
# 路径与依赖
# --------------------------------------------------------------------------- #
def work_dir(cfg):
    raw = (cfg["task"]["paths"].get("work_dir") or "").strip()
    p = Path(raw) if raw else (PIPELINE_DIR / "work")
    p = p.resolve()  # 统一绝对路径：子脚本 cwd 也用它，相对路径会导致 work/work 嵌套
    p.mkdir(parents=True, exist_ok=True)
    return p


def out_dir(cfg):
    raw = (cfg["task"]["paths"].get("output_dir") or "").strip()
    p = Path(raw) if raw else (PIPELINE_DIR / "output")
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_deps(cfg, log):
    d = cfg["deps"]
    py = d.get("python") or sys.executable
    if not (py and Path(py).is_file()):
        py = sys.executable
    node = d.get("node") or shutil.which("node") or ""
    if node and not Path(node).is_file():
        node = shutil.which("node") or ""
    # 模型：优先 deps.model（手动指定目录），否则按 transcribe.model_size 找 models/<尺寸>。
    # 以前这里写死 "small"，导致界面/配置里换成 medium 也不会生效。
    size = str((cfg.get("transcribe") or {}).get("model_size") or "small").strip() or "small"
    model = str(d.get("model") or "").strip() or str(TOOL_DIR / "models" / size)
    if not (Path(model) / "model.bin").is_file():
        log("提示：本地没有 %s，首次转写会自动下载「%s」（需联网）" % (model, size))
    return {"python": py, "node": node, "chrome": d.get("chrome", ""),
            "model": model, "size": size, "curl": d.get("curl", "curl"),
            "cdp_port": d.get("cdp_port", 9222)}


# ---- 模型选择（界面用） ---------------------------------------------------- #
# 尺寸越大越准也越慢；第一项是默认值。
MODEL_CHOICES = [
    ("tiny", "最快、最不准，只适合试跑流程"),
    ("base", "快，准确率一般"),
    ("small", "速度与准确率均衡（默认）"),
    ("medium", "更准，大约慢 2–3 倍；中文同音字明显减少"),
    ("large-v3", "最准，很慢，内存吃紧慎选"),
]


def _has_model(p):
    try:
        return (Path(p) / "model.bin").is_file()
    except OSError:
        return False


def models_info(cfg):
    """界面用：当前选了哪个、本地装了哪些、哪些需要联网下载。"""
    t = cfg.get("transcribe") or {}
    deps = cfg.get("deps") or {}
    cur = str(t.get("model_size") or "small").strip() or "small"
    explicit = str(deps.get("model") or "").strip()
    root = TOOL_DIR / "models"

    local = {}
    if root.is_dir():
        for sub in sorted(root.iterdir()):
            if sub.is_dir() and _has_model(sub):
                try:
                    mb = round((sub / "model.bin").stat().st_size / 1048576, 1)
                except OSError:
                    mb = None
                local[sub.name] = {"path": str(sub), "size_mb": mb}

    known = [n for n, _ in MODEL_CHOICES]
    opts = []
    for name in known + [n for n in local if n not in known]:
        have = local.get(name) or {}
        opts.append({"size": name, "desc": dict(MODEL_CHOICES).get(name, "本地自定义模型"),
                     "local": bool(have), "size_mb": have.get("size_mb")})

    if explicit and _has_model(explicit):
        eff, kind = explicit, "explicit"       # 手动指定的目录优先
    elif cur in local:
        eff, kind = local[cur]["path"], "local"
    else:
        eff, kind = "", "download"             # 本地没有 → 首次转写自动下

    return {"current": cur, "dir": str(root), "options": opts,
            "explicit": explicit, "effective": eff, "kind": kind}


def safe_name(s, maxlen=60):
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", str(s or "")).strip()
    s = re.sub(r"\s+", " ", s)
    return (s[:maxlen] or "未命名").strip()


# ---- 文案/精校稿的命名与识别 ---------------------------------------------- #
# 文件名固定为「编号_标题_视频id.txt」。带 id 是为了换来源后仍能认出归属：
# 编号会从 001 重排，只靠编号/标题会把上一个任务的文案当成这次的。
def _text_name(it):
    return "%03d_%s_%s.txt" % (int(it.get("index") or 0),
                              safe_name(it.get("title") or "", 40),
                              str(it.get("id") or "unknown"))


def _text_path(work, sub, it):
    return Path(work) / sub / _text_name(it)


def _find_text(d, it):
    """找该条目已有的文案/精校稿：先标准名，再「编号_*_id.txt」兜底（标题改过也能认）。"""
    d = Path(d)
    if not d.is_dir():
        return None
    p = d / _text_name(it)
    if p.is_file() and p.stat().st_size > 30:
        return p
    for f in sorted(d.glob("%03d_*_%s.txt" % (int(it.get("index") or 0), str(it.get("id") or "")))):
        if f.is_file() and f.stat().st_size > 30:
            return f
    return None


def _orphan_count(d, items):
    """目录里不属于本次清单的 txt（上一轮任务的残留），仅用于提示，不参与加工。"""
    d = Path(d)
    if not d.is_dir():
        return 0
    ids = [str(it.get("id") or "") for it in items]
    n = 0
    for f in d.glob("*.txt"):
        if not any(i and f.stem.endswith("_" + i) for i in ids):
            n += 1
    return n


# --------------------------------------------------------------------------- #
# 清单（items.json）—— 全流程唯一索引
# --------------------------------------------------------------------------- #
def items_path(work):
    return work / "items.json"


def load_items(work):
    p = items_path(work)
    if not p.is_file():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_items(work, items):
    items_path(work).write_text(
        json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _title_from_stem(stem):
    return re.sub(r"^[\s\d._\-]+", "", stem).strip() or stem


def _scan_media(d):
    files = [p for p in Path(d).rglob("*")
             if p.is_file() and p.suffix.lower() in MEDIA_EXT]
    def key(p):
        m = re.match(r"(\d+)", p.name)
        return (0, int(m.group(1)), p.name) if m else (1, 0, p.name)
    return sorted(files, key=key)


def _collect_local(raw):
    """本地来源支持多行：每行一个文件夹或视频文件路径。返回 (文件列表, 说明)。"""
    files, notes = [], []
    lines = [x.strip().strip('"').strip("'")
             for x in re.split(r"[\r\n]+", raw or "") if x.strip()]
    for line in lines:
        q = Path(line)
        if q.is_dir():
            got = _scan_media(q)
            notes.append("%s：%d 个" % (q.name or str(q), len(got)))
            files.extend(got)
        elif q.is_file() and q.suffix.lower() in MEDIA_EXT:
            files.append(q)
            notes.append("%s：1 个" % q.name)
        elif q.is_file():
            notes.append("跳过非媒体文件 %s" % q.name)
        else:
            notes.append("路径不存在 %s" % line)
    seen, out = set(), []
    for f in files:
        key = str(f.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out, notes


# --------------------------------------------------------------------------- #
# 步骤一：解析来源
# --------------------------------------------------------------------------- #
def _extract_url(text):
    text = (text or "").strip()
    m = re.search(r"https?://[^\s，。；、\"'<>）】]+", text)
    return (m.group(0) if m else text).rstrip("，。；")


URL_RE = re.compile(r"https?://[^\s，。；、\"'<>）】]+")


def _extract_urls(text):
    """从整段分享文案里抽出所有链接（一行一个或多个都行）。"""
    return [u.rstrip("，。；、") for u in URL_RE.findall(text or "")]


def _resolve_redirect(url, referer):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.geturl() or url
    except Exception:
        return url


def detect_platform(url):
    """识别来源平台：douyin / xhs / unknown。抖音为默认，保证旧配置零改动。"""
    u = (url or "").lower()
    if "xiaohongshu.com" in u or "xhslink." in u or "xhs." in u:
        return "xhs"
    if "douyin.com" in u or "iesdouyin." in u:
        return "douyin"
    return "unknown"


def parse_target(url):
    """识别链接类型，返回 (kind, value)。抖音专用（小红书走 step_source 分支）。"""
    m = re.search(r"mix_id=(\d{10,})", url) or \
        re.search(r"/(?:collection|mix)/(\d{10,})", url)
    if m:
        return "mix", m.group(1)
    m = re.search(r"/video/(\d{10,})", url)
    if m:
        return "video", m.group(1)
    m = re.search(r"\b(\d{18,20})\b", url)
    if m:
        return "video", m.group(1)
    return "unknown", ""


def _step_source_xhs(cfg, dep, log, work, src, urls, raw):
    """小红书来源：分享链接/笔记ID → items.json + collection_full.json。

    与抖音同构，只是解析脚本换成 scripts/xhs_resolve.js。
    注意：小红书视频笔记必须带有效 xsec_token；token 过期/被风控时脚本会报错退出。
    """
    node = dep.get("node")
    if not node:
        return {"ok": False, "error": "未找到 node.exe，无法解析小红书链接"}
    _ensure_chrome(cfg, dep, log, work)
    env = dict(os.environ)
    # 小红书脚本自己探测「已登录小红书」的 CDP 端口：抖音用的 9222 往往没登录小红书
    env.pop("CDP_PORT", None)
    env.update({"NOTE_URLS": ",".join(urls),
                "WORK_DIR": str(work), "REFERER": "https://www.xiaohongshu.com/"})
    log("解析小红书笔记（%d 条链接）…" % len(urls))
    r = subprocess.run([node, str(PIPELINE_DIR / "scripts" / "xhs_resolve.js")],
                       cwd=str(work), env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=900)
    for line in (r.stdout or "").strip().splitlines()[-12:]:
        log("  " + line)
    meta = work / "collection_full.json"
    if r.returncode != 0 or not meta.is_file():
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-3:]
        return {"ok": False, "error": "小红书解析失败：%s。请确认链接带有效 xsec_token、"
                                      "且抓取用的 Chrome 能正常打开小红书（可能需扫码登录）" % (" / ".join(tail) or "无输出")}
    data = json.loads(meta.read_text(encoding="utf-8"))
    if not data:
        return {"ok": False, "error": "小红书清单为空：链接的 token 可能已过期，或被风控拦截"}
    items = []
    for m in data:
        items.append({"index": int(m.get("index") or len(items) + 1), "id": str(m["id"]),
                      "title": safe_name(m.get("desc") or m.get("title") or ("笔记%d" % len(items))),
                      "media": None, "transcript": None, "chars": 0,
                      "duration_ms": m.get("duration_ms")})
    save_items(work, items)
    (work / "source.json").write_text(json.dumps(
        {"kind": "url", "platform": "xhs", "raw": raw, "urls": urls, "count": len(items)},
        ensure_ascii=False, indent=2), encoding="utf-8")
    log("共 %d 条 → items.json（小红书）" % len(items))
    vcnt = sum(1 for m in data if m.get("has_video"))
    return {"ok": True, "kind": "xhs", "total": len(items), "videos": vcnt,
            "art": {"path": str(work / "items.json"), "label": "清单文件",
                    "count": len(items), "sample": "index.html 里的「查看清单」可预览"}}


def step_source(cfg, dep, log):
    work = work_dir(cfg)
    src = cfg["task"]["source"]
    kind = (src.get("kind") or "url").lower()
    name = cfg["task"].get("name") or "未命名任务"

    if kind == "local":
        rawp = (src.get("local_dir") or "").strip()
        if not rawp:
            return {"ok": False, "error": "还没指定本地视频。请在运行页顶部「本地视频」里选文件夹，"
                                          "或直接把视频文件路径粘进去（一行一个）"}
        files, notes = _collect_local(rawp)
        for note in notes:
            log("本地来源 · %s" % note)
        if not files:
            return {"ok": False, "error": "没找到可加工的媒体文件。支持 " + MEDIA_EXT_HINT +
                                          "；路径检查结果：" + ("；".join(notes[:4]) or "无")}
        items = []
        for i, f in enumerate(files, 1):
            items.append({"index": i, "id": f.stem, "title": _title_from_stem(f.stem),
                          "media": str(f), "transcript": None, "chars": 0})
        save_items(work, items)
        (work / "source.json").write_text(json.dumps(
            {"kind": "local", "local_dir": rawp, "files": len(items)},
            ensure_ascii=False, indent=2), encoding="utf-8")
        log("本地源：%d 个媒体文件 → items.json" % len(items))
        return {"ok": True, "kind": "local", "total": len(items),
                "art": {"path": str(work / "items.json"), "label": "清单文件",
                        "count": len(items), "sample": rawp}}

    # kind == url：支持一次粘贴多条链接（多个合集 / 单条视频混填）
    raw = src.get("url") or ""
    if not raw.strip():
        return {"ok": False, "error": "还没填写来源。请在运行页顶部「数据来源」里粘贴分享链接，"
                                      "或切换为「本地视频目录」"}
    urls = _extract_urls(raw)

    # ---- 小红书平台分支 ----
    # 只要来源里出现小红书链接就走这条；抖音路径保持原样、一字不改。
    if any(detect_platform(u) == "xhs" for u in urls):
        return _step_source_xhs(cfg, dep, log, work, src, urls, raw)

    referer = src.get("referer") or "https://www.douyin.com/"
    if not urls:
        # 抖音「口令」分享（##XXXX##[抖音口令]）不含 http 链接，浏览器无法离线还原。
        # 明确告诉用户去复制真正的链接，而不是报含糊的「没找到链接」。
        code = re.search(r"##([A-Za-z0-9_-]{4,32})##\s*\[抖音口令\]", raw)
        if code or "抖音口令" in raw:
            token = ("（%s）" % code.group(1)) if code else ""
            return {"ok": False,
                    "error": "检测到抖音口令%s，但这段口令里没有 http 链接，本地无法离线还原。"
                             "请在抖音里打开该合集 → 分享 → 复制链接，"
                             "粘贴带 v.douyin.com 或 www.douyin.com/collection/ 的链接后再运行。"
                             % token}
        return {"ok": False, "error": "这段文字里没有找到可用的链接（应以 http:// 或 https:// 开头）"}

    mix_ids, video_ids, bad = [], [], []
    for u in urls:
        if "v.douyin.com" in u:
            u2 = _resolve_redirect(u, referer)
            log("短链解析 → %s" % u2)
            u = u2
        k, v = parse_target(u)
        if k == "mix" and v not in mix_ids:
            mix_ids.append(v)
        elif k == "video" and v not in video_ids and v not in mix_ids:
            video_ids.append(v)
        elif k == "unknown":
            bad.append(u)
    log("识别到 %d 个合集、%d 条单独视频%s"
        % (len(mix_ids), len(video_ids), ("，%d 个链接无法识别" % len(bad)) if bad else ""))
    if not mix_ids and not video_ids:
        return {"ok": False, "error": "无法识别这些链接。目前支持抖音单条视频、合集/收藏夹链接，"
                                      "或改用本地视频目录模式。首个链接：%s" % (bad[0] if bad else urls[0])}

    # 单条视频链接若属于某个合集，先解析出 mix_id，按合集整体抓（否则只会下 1 条）
    if video_ids:
        node = dep.get("node")
        if node:
            _ensure_chrome(cfg, dep, log, work)
            env = dict(os.environ)
            env.update({"VIDEO_IDS": ",".join(video_ids), "CDP_PORT": str(dep["cdp_port"]),
                        "WORK_DIR": str(work)})
            log("检查单条视频是否属于合集…")
            try:
                r = subprocess.run([node, str(PIPELINE_DIR / "scripts" / "resolve_mix.js")],
                                   cwd=str(work), env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=900)
                for line in (r.stdout or "").strip().splitlines():
                    if line.startswith(("MIX ", "SINGLE ")):
                        log("  " + line)
                mf = work / "mix_resolve.json"
                if mf.is_file():
                    res = json.loads(mf.read_text(encoding="utf-8"))
                    promoted = []
                    for vid in list(video_ids):
                        mi = (res.get(vid) or {}).get("mix_id")
                        if mi:
                            if mi not in mix_ids:
                                mix_ids.append(mi)
                            video_ids.remove(vid)
                            promoted.append(vid)
                    if promoted:
                        log("其中 %d 条属于合集，已改为按合集整体抓取" % len(promoted))
            except Exception as e:
                log("合集解析失败（继续按单条处理）：%s" % e)

    raw_list = []
    if mix_ids:
        node = dep["node"]
        if not node:
            return {"ok": False, "error": "未找到 node.exe，无法抓取合集清单（单条视频链接不需要 node）"}
        _ensure_chrome(cfg, dep, log, work)
        env = dict(os.environ)
        env.update({"MIX_IDS": ",".join(mix_ids), "MIX_ID": mix_ids[0],
                    "CDP_PORT": str(dep["cdp_port"]), "WORK_DIR": str(work),
                    "REFERER": referer})
        log("抓取合集清单（%d 个合集）…" % len(mix_ids))
        r = subprocess.run([node, str(PIPELINE_DIR / "scripts" / "fetch_all.js")],
                           cwd=str(work), env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=3600)
        tail = (r.stdout or "").strip().splitlines()[-3:]
        log("清单抓取 rc=%d | %s" % (r.returncode, " / ".join(tail)))
        meta = work / "collection_full.json"
        if not meta.is_file():
            return {"ok": False, "error": "未生成清单文件：" + (r.stderr or r.stdout or "")[:300]}
        raw_list = json.loads(meta.read_text(encoding="utf-8"))

    items, seen = [], set()
    for i, vid in enumerate(video_ids, 1):
        if vid in seen:
            continue
        seen.add(vid)
        items.append({"index": len(items) + 1, "id": vid,
                      "title": "单条视频%d" % i, "media": None,
                      "transcript": None, "chars": 0})
    for m in raw_list:
        mid = str(m.get("id") or "")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        items.append({"index": len(items) + 1, "id": mid,
                      "title": safe_name(m.get("desc") or ("第%d条" % (len(items) + 1))),
                      "media": None, "transcript": None, "chars": 0,
                      "duration_ms": m.get("duration_ms")})
    if not items:
        return {"ok": False, "error": "清单为空：链接可能失效、合集未公开，或登录态不足（需要先在抓取用的 Chrome 里登录抖音）"}

    # 单条视频也要落 collection_full.json，下载脚本复用同一入口
    (work / "collection_full.json").write_text(
        json.dumps([{"index": it["index"], "id": it["id"], "desc": it["title"]}
                    for it in items], ensure_ascii=False, indent=2), encoding="utf-8")
    save_items(work, items)
    (work / "source.json").write_text(json.dumps(
        {"kind": "url", "raw": raw, "urls": urls, "mix_ids": mix_ids,
         "video_ids": video_ids, "unrecognized": bad},
        ensure_ascii=False, indent=2), encoding="utf-8")
    log("共 %d 条 → items.json" % len(items))
    return {"ok": True, "kind": "mix" if mix_ids else "video",
            "total": len(items), "mixes": len(mix_ids), "videos": len(video_ids),
            "unrecognized": len(bad),
            "art": {"path": str(work / "items.json"), "label": "清单文件",
                    "count": len(items), "sample": "index.html 里的「查看清单」可预览"}}


def _ensure_chrome(cfg, dep, log, work):
    chrome = dep["chrome"]
    port = dep["cdp_port"]
    if not (chrome and Path(chrome).is_file()):
        log("未找到 Chrome，跳过自动启动（若 CDP 已在运行仍可继续）")
        return
    try:
        urllib.request.urlopen("http://127.0.0.1:%s/json/version" % port, timeout=3).read()
        log("CDP 已在运行")
        return
    except Exception:
        pass
    log("启动 CDP Chrome …")
    # 抖音风控会把被标记的 profile 打成「验证码中间页」，此时换全新 profile 才管用。
    # 旧 cdp_profile 已中招，保留仅作参考；默认使用较新的 cdp_profile_fresh。
    profile = str(Path(work) / "cdp_profile_fresh")
    subprocess.Popen([chrome, "--headless=new", "--no-sandbox", "--disable-gpu",
                      "--disable-dev-shm-usage", "--remote-debugging-port=%s" % port,
                      "--user-data-dir=%s" % profile, "--no-first-run", "about:blank"],
                     creationflags=0x00000008)
    for _ in range(20):
        time.sleep(1)
        try:
            urllib.request.urlopen("http://127.0.0.1:%s/json/version" % port, timeout=2).read()
            log("CDP 就绪")
            return
        except Exception:
            pass
    log("CDP 未就绪，抓取可能失败")


# --------------------------------------------------------------------------- #
# 步骤二：下载
# --------------------------------------------------------------------------- #
def _sync_media(work, items, by_id=True):
    """把 videos/ 里已存在的文件回填到 items，并返回已有可用媒体的条数。

    by_id=True（联网来源）时**只认文件名里带本次视频 id 的文件**。
    换来源后编号会从 001 重新开始，若按编号认，上一个任务留下的
    001_旧id.mp4 会被当成本次第一条的视频，下载被跳过、转写转错内容。
    """
    vdir = Path(work) / "videos"
    by_vid = {}
    if vdir.is_dir():
        for f in vdir.iterdir():
            if f.suffix.lower() not in MEDIA_EXT or not f.is_file():
                continue
            m = re.match(r"\d+_(.+)$", f.stem)
            if m:
                by_vid[m.group(1)] = f
    n = 0
    for it in items:
        cur = it.get("media")
        cur_ok = bool(cur) and Path(cur).is_file()
        if not by_id:                      # 本地来源：media 是源目录里的原文件，按存在性判断
            if cur_ok:
                n += 1
            continue
        vid = str(it.get("id") or "")
        f = by_vid.get(vid)
        if f is None and cur_ok and Path(cur).stem.endswith("_" + vid):
            f = Path(cur)                  # 清单里记着、且 id 对得上（可能被挪到别处）
        if f is not None:
            it["media"] = str(f)
            n += 1
        else:
            it["media"] = None             # 编号撞上但 id 不符：不能认，清掉重新下载
    return n


def _sync_media_step(cfg, work, items):
    """按来源类型选择识别方式：本地源看文件在不在，联网源必须 id 对得上。"""
    kind = (cfg["task"]["source"].get("kind") or "url").lower()
    return _sync_media(work, items, by_id=(kind != "local"))


def _media_art(work, items):
    """下载步骤的产物信息：只统计本次清单认领的视频，旧任务残留另做提示。"""
    vdir = Path(work) / "videos"
    files = []
    for it in items:
        p = it.get("media")
        if p and Path(p).is_file():
            files.append(Path(p))
    files = sorted(set(files))
    if not files and vdir.is_dir():        # 还没回填时兜底看目录
        files = sorted(p for p in vdir.iterdir()
                       if p.is_file() and p.suffix.lower() in MEDIA_EXT)
    size = sum(p.stat().st_size for p in files)
    all_in_dir = len([p for p in vdir.iterdir()
                      if p.is_file() and p.suffix.lower() in MEDIA_EXT]) if vdir.is_dir() else len(files)
    return {"path": str(vdir), "label": "视频文件夹", "count": len(files),
            "size_mb": round(size / 1048576, 1),
            "sample": files[0].name if files else "",
            "sample_path": str(files[0]) if files else "",
            "orphan": max(0, all_in_dir - len(files))}


def _text_art(d, label, items, key="transcript"):
    """文案类产物：条数 + 总大小 + 第一篇文件名（界面要能点着定位）。"""
    d = Path(d)
    paths = []
    seen = set()
    for it in items:
        p = it.get(key)
        if p and Path(p).is_file() and Path(p) not in seen:
            seen.add(Path(p))
            paths.append(Path(p))
    paths.sort()
    total = 0
    for p in paths:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return {"path": str(d), "label": label, "count": len(paths),
            "size_mb": round(total / 1048576, 2),
            "sample": paths[0].name if paths else "",
            "sample_path": str(paths[0]) if paths else "",
            "orphan": _orphan_count(d, items)}


def _wait_readable(paths, log, timeout=45):
    """刚下载完的文件常被杀毒/索引/同步盘短暂独占，此时 ffmpeg 会以 rc=5 秒退。

    下载步骤收尾时先等这些文件真正可读，避免紧接着的转写整批失败。
    """
    pending = [Path(p) for p in paths if p and Path(p).is_file()]
    t0 = time.time()
    waited = False
    while pending:
        still = []
        for p in pending:
            try:
                with open(p, "rb") as f:
                    f.read(65536)
            except OSError:
                still.append(p)
        if not still:
            break
        if time.time() - t0 >= timeout:
            log("  ! %d 个文件仍被占用，转写可能会失败（可稍后单独重跑「提取文案」）" % len(still))
            return False
        if not waited:
            log("  等待文件释放占用（杀毒/索引/同步盘正在扫描刚下载的文件）…")
            waited = True
        time.sleep(3)
        pending = still
    if waited:
        log("  文件已可读，继续")
    return True


def step_download(cfg, dep, log):
    work = work_dir(cfg)
    items = load_items(work)
    if not items:
        return {"ok": False, "error": "没有清单，请先执行「解析来源」"}

    got = _sync_media_step(cfg, work, items)
    save_items(work, items)
    art = _media_art(work, items)
    if art["orphan"]:
        log("提示：videos 里还有 %d 个文件不属于本次清单（上一轮任务留下的），不会被使用" % art["orphan"])
    if got >= len(items):
        log("全部 %d 条已有媒体文件，跳过下载" % got)
        log("视频位置：%s（%d 个文件 / %.1f MB）" % (art["path"], art["count"], art["size_mb"]))
        return {"ok": True, "total": len(items), "have": got, "downloaded": 0, "art": art}

    if (cfg["task"]["source"].get("kind") or "url").lower() == "local":
        return {"ok": False, "error": "本地源有 %d 条文件已不存在，请检查目录" % (len(items) - got)}

    node = dep["node"]
    if not node:
        return {"ok": False, "error": "未找到 node.exe，无法下载"}
    _ensure_chrome(cfg, dep, log, work)
    # 每次按当前清单重写，避免上一轮任务留下的旧条目让下载数量对不上
    # 小红书需保留 source_url / has_video / xsec_token（下载脚本据此回页面取地址）
    meta = work / "collection_full.json"
    try:
        _old = {str(x["id"]): x for x in json.loads(meta.read_text(encoding="utf-8"))}
    except Exception:
        _old = {}
    data = []
    for it in items:
        row = {"index": it["index"], "id": it["id"], "desc": it.get("title", "")}
        prev = _old.get(str(it["id"]), {})
        for k in ("source_url", "has_video", "xsec_token", "author", "duration_ms"):
            if k in prev:
                row[k] = prev[k]
        data.append(row)
    meta.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    total = len(data)
    batch = max(1, int(cfg["download"].get("batch", 20)))
    env = dict(os.environ)
    env.update({"CDP_PORT": str(dep["cdp_port"]), "WORK_DIR": str(work),
                "PY": dep["python"], "CURL": dep["curl"],
                "REFERER": cfg["task"]["source"].get("referer") or "https://www.douyin.com/"})

    # 平台分发：小红书用 xhs_download.js，抖音保持 download_v5.js
    sf = work / "source.json"
    platform = "douyin"
    try:
        platform = json.loads(sf.read_text(encoding="utf-8")).get("platform", "douyin") if sf.is_file() else "douyin"
    except Exception:
        platform = "douyin"
    if platform == "xhs":
        # 小红书脚本自己探测登录态端口，别把抖音的 cdp_port 硬塞进去
        env.pop("CDP_PORT", None)
    if platform == "xhs":
        env["REFERER"] = "https://www.xiaohongshu.com/"
    download_script = "xhs_download.js" if platform == "xhs" else "download_v5.js"
    log("下载脚本：%s（平台 %s）" % (download_script, platform))

    n = got
    tries = 0
    while n < total:
        # START 必须指向第一条缺媒体的条目；写死 0 会让第二批反复跳过已下完的前 batch 条，
        # 后面的条目永远不被尝试，最后被误报成「下载失败」。
        next_i = next((i for i, it in enumerate(items)
                       if not (it.get("media") and Path(it["media"]).is_file())), total)
        env2 = dict(env, START=str(next_i), LIMIT=str(min(batch, total - next_i)))
        log("下载第 %d 批（已有 %d/%d）…" % (n // batch + 1, n, total))
        r = subprocess.run([node, str(PIPELINE_DIR / "scripts" / download_script)],
                           cwd=str(work), env=env2, capture_output=True, text=True, encoding='utf-8', errors='replace',
                           timeout=3600)
        tail = (r.stdout or "").strip().splitlines()[-2:]
        err_tail = (r.stderr or "").strip().splitlines()[-2:]
        log("下载 rc=%d | %s%s" % (r.returncode, " / ".join(tail),
                                   (" ｜ stderr: " + " / ".join(err_tail)) if err_tail else ""))
        new = _sync_media_step(cfg, work, items)
        save_items(work, items)
        if new <= n:
            if r.returncode != 0 and tries < 2:
                tries += 1
                log("  下载脚本异常退出，%d 秒后重试（%d/2）" % (5 * tries, tries))
                time.sleep(5 * tries)
                continue
            log("本批无新增，停止（可能有链接需手动补抓）")
            if r.returncode == 5 and not (r.stdout or "").strip():
                log("  ! rc=5 且无输出：通常是安全软件/系统策略阻止了后台进程启动。"
                    "可改用带窗口的「启动流水线.bat」再跑一次，窗口里能看到真实报错")
            break
        n = new
    art = _media_art(work, items)
    log("视频位置：%s（%d 个文件 / %.1f MB）" % (art["path"], art["count"], art["size_mb"]))
    if n > got:
        # 新下载的文件可能还在被扫描，先等可读，否则紧接着的转写会整批 rc=5
        _wait_readable([it.get("media") for it in items], log)
    miss = [it for it in items if not (it.get("media") and Path(it["media"]).is_file())]
    if miss:
        log("! 仍有 %d 条没拿到视频：%s" % (
            len(miss), "、".join("#%d %s" % (m["index"], m.get("id")) for m in miss[:5])))
        return {"ok": False, "total": total, "have": n, "downloaded": max(0, n - got),
                "art": art, "missing": len(miss),
                "error": "%d 条下载失败（共 %d 条）。常见原因：链接失效、需要登录、"
                         "或视频已删除；详见日志" % (len(miss), total)}
    return {"ok": True, "total": total, "have": n, "downloaded": max(0, n - got), "art": art}


# --------------------------------------------------------------------------- #
# 步骤三：提取文案
# --------------------------------------------------------------------------- #
def _ffmpeg_diag(src, log):
    """转写因 ffmpeg 失败时，补一次可读的诊断信息（路径/临时目录/返回码/错误）。"""
    try:
        import tempfile
        ff = vt.find_ffmpeg()
        log("    诊断：文件存在=%s 大小=%s 临时目录=%s" % (
            Path(src).is_file(),
            Path(src).stat().st_size if Path(src).is_file() else "-",
            tempfile.gettempdir()))
        wav = Path(tempfile.mkdtemp(prefix="vt_diag_")) / "a.wav"
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
                            "-i", str(src),
                            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace')
        log("    诊断：ffmpeg rc=%d 产出=%s 错误=%s" % (
            r.returncode, wav.is_file(),
            (r.stderr or "").strip()[-300:] or "（无输出）"))
    except Exception as e:
        log("    诊断本身失败：%s" % e)


def step_transcribe(cfg, dep, log):
    work = work_dir(cfg)
    items = load_items(work)
    if not items:
        return {"ok": False, "error": "没有清单，请先执行「解析来源」"}
    _sync_media_step(cfg, work, items)
    tdir = work / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    t = cfg["transcribe"]
    limit = int(t.get("limit") or 0)

    todo, missing, have = [], [], 0
    want_simp = bool(t.get("to_simplified", True))
    fixed = 0
    for it in items:
        f = _find_text(tdir, it)          # 只认带本条 id 的文案，旧任务的同编号文案不算
        if f is not None:
            if want_simp:
                # 旧稿可能是繁体：已有的文案也补一次繁转简，不必重跑转写
                old = f.read_text(encoding="utf-8", errors="replace")
                new = vt.to_simplified(old)
                if new != old:
                    f.write_text(new, encoding="utf-8")
                    fixed += 1
                    log("  转简体：%s" % f.name)
            it["transcript"] = str(f)
            it["chars"] = len(f.read_text(encoding="utf-8", errors="replace"))
            have += 1
            continue
        it["transcript"] = None
        media = it.get("media")
        if not media or not Path(media).is_file():
            missing.append(it)
            continue
        todo.append(it)
    save_items(work, items)
    if limit:
        todo = todo[:limit]
    log("待转写 %d 条｜已有文案 %d 条｜缺媒体 %d 条" % (len(todo), have, len(missing)))
    orphan = _orphan_count(tdir, items)
    if orphan:
        log("提示：transcripts 里还有 %d 篇不属于本次清单的旧文案，已忽略（不会混用）" % orphan)
    if fixed:
        log("已有文案里 %d 篇由繁体转成了简体（原文件已更新）" % fixed)
    if missing:
        log("  ! 缺媒体的条目：%s" % "、".join("#%d %s" % (m["index"], m.get("title") or m.get("id"))
                                          for m in missing[:5]))
    if not todo:
        _art = _text_art(tdir, "文案文件夹", items)
        if missing and not have:
            return {"ok": False,
                    "error": "清单里 %d 条都没有视频文件，请先运行「下载媒体」" % len(missing),
                    "missing": len(missing)}
        return {"ok": True, "done": 0, "msg": "全部已有文案", "art": _art} if have else \
               {"ok": True, "done": 0, "msg": "没有可转写的条目", "art": _art}

    done = fail = 0
    for i, it in enumerate(todo, 1):
        src = Path(it["media"])
        out = _text_path(work, "transcripts", it)
        log("[%d/%d] %s" % (i, len(todo), src.name))
        segs = None
        use_src, copied, copy_dir = src, None, None
        for attempt in range(5):
            try:
                segs, _info = vt.run_transcribe(
                    str(use_src), model_dir=dep["model"], size=t.get("model_size", "small"),
                    language=t.get("language", "zh"), device=t.get("device", "cpu"),
                    compute_type=t.get("compute_type", "int8"),
                    beam_size=int(t.get("beam_size", 1)), vad=True,
                    simplify=want_simp,
                    on_status=lambda m: log("  " + m))
                break
            except Exception as e:
                msg = str(e)
                # 新建/同步盘里的文件常被杀毒或索引程序短暂独占（ffmpeg 返回码 5）：
                # 先换成临时副本（副本刚创建，不会被扫描进程盯上），再退避重试
                if "ffmpeg" in msg.lower():
                    if copied is None and attempt == 0:
                        try:
                            copy_dir = Path(tempfile.mkdtemp(prefix="vtcopy_"))
                            copied = copy_dir / src.name
                            shutil.copy2(src, copied)
                            use_src = copied
                            log("  原文件读不了，改用临时副本重试…")
                            continue
                        except Exception as ce:
                            log("  复制临时副本失败：%s" % str(ce)[:160])
                    if attempt < 4:
                        wait = (3, 6, 10, 15)[attempt]
                        log("  ffmpeg 失败，%d 秒后重试（%d/4）：%s"
                            % (wait, attempt + 1, msg.strip().splitlines()[-1][:160]))
                        time.sleep(wait)
                        continue
                fail += 1
                log("  ✗ 失败：%s" % msg[:300])
                log("    若提示 ffmpeg 返回码 5，通常是文件正被杀毒软件/索引占用：等几分钟后单独重跑「提取文案」即可")
                _ffmpeg_diag(src, log)
                break
        if copy_dir is not None:
            try:
                shutil.rmtree(copy_dir, ignore_errors=True)
            except Exception:
                pass
        if segs is None:
            save_items(work, items)
            continue
        text = vt.format_output(segs, "txt")
        if not text.strip():
            # 纯音乐/无人声：写占位，避免下次重复转写
            text = "（本视频未识别到有效语音）\n"
        vt.write_text(str(out), text)
        it["transcript"] = str(out)
        it["chars"] = len(text)
        done += 1
        log("  ✓ %d 段 / %d 字" % (len(segs), len(text)))
        save_items(work, items)
    return {"ok": fail == 0, "done": done, "fail": fail,
            "art": _text_art(tdir, "文案文件夹", items),
            **({"error": "%d 条转写失败，详见日志" % fail} if fail else {})}


# --------------------------------------------------------------------------- #
# 步骤四：精校
# --------------------------------------------------------------------------- #
def step_polish(cfg, dep, log):
    work = work_dir(cfg)
    items = load_items(work)
    tdir = work / "transcripts"
    pdir = work / "polished"
    pdir.mkdir(parents=True, exist_ok=True)
    if not items:
        return {"ok": False, "error": "没有清单，请先执行「解析来源」"}
    if not tdir.is_dir():
        return {"ok": False, "error": "没有文案目录，请先执行「提取文案」"}

    rules = load_config(cfg["polish"].get("rules_file", "polish_rules.json")).get("rules", [])
    rules = [(r[0], r[1]) for r in rules if isinstance(r, (list, tuple)) and len(r) >= 2]
    # 只精校本次清单里的文案：扫全目录会把上一轮任务的旧稿一起处理，报告和产物都会串味
    files, seen = [], set()
    for it in items:
        p = it.get("transcript")
        if p and Path(p).is_file() and Path(p) not in seen:
            seen.add(Path(p))
            files.append(Path(p))
    files.sort()
    if not files:
        return {"ok": False,
                "error": "本次清单还没有文案：先运行「提取文案」；若它提示缺媒体，则要先运行「下载媒体」"}
    orphan = _orphan_count(tdir, items)
    if orphan:
        log("提示：transcripts 里还有 %d 篇不属于本次清单的旧文案，本次不参与精校" % orphan)

    changed = 0
    report = ["# 精校报告", "",
              "> 原始文案不覆盖；仅按词表做高置信替换。词表 %d 条。" % len(rules), ""]
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        hits = []
        for old, new in rules:
            # `re:正则` 前缀按正则替换（一条规则覆盖同音错字的多种写法），其余按纯文本替换
            if old.startswith("re:"):
                try:
                    text, c = re.subn(old[3:], new, text)
                except re.error as e:
                    log("  词表正则无效，已跳过：%s（%s）" % (old, e))
                    continue
                if c:
                    hits.append("%s→%s×%d" % (old[3:], new, c))
            else:
                c = text.count(old)
                if c:
                    text = text.replace(old, new)
                    hits.append("%s→%s×%d" % (old, new, c))
        (pdir / f.name).write_text(text, encoding="utf-8")
        if hits:
            changed += 1
            report.append("- %s：%s" % (f.name, "; ".join(hits)))
    report.append("")
    report.append("共 %d 篇，%d 篇有替换。" % (len(files), changed))
    (work / "精校报告.md").write_text("\n".join(report) + "\n", encoding="utf-8")

    for it in items:
        cand = pdir / Path(it.get("transcript") or "").name if it.get("transcript") else None
        if cand and cand.is_file():
            it["polished"] = str(cand)
        else:
            it["polished"] = None
    save_items(work, items)
    log("精校完成：%d 篇，%d 篇有替换" % (len(files), changed))
    return {"ok": True, "scanned": len(files), "changed": changed,
            "art": _text_art(pdir, "精校稿文件夹", items, key="polished")}


# --------------------------------------------------------------------------- #
# 步骤五：整理归类
# --------------------------------------------------------------------------- #
def _item_text(it):
    for key in ("polished", "transcript"):
        p = it.get(key)
        if p and Path(p).is_file():
            return Path(p).read_text(encoding="utf-8", errors="replace")
    return ""


def _match_rule(it, text, rule):
    has_cond = False
    idx = it["index"]
    if rule.get("index"):
        has_cond = True
        if idx not in rule["index"]:
            return False
    rng = rule.get("index_range")
    if rng and len(rng) >= 2:
        has_cond = True
        if not (int(rng[0]) <= idx <= int(rng[1])):
            return False
    rx = rule.get("title_regex")
    if rx:
        has_cond = True
        if not re.search(rx, it.get("title") or ""):
            return False
    kws = rule.get("keywords")
    if kws:
        has_cond = True
        hits = sum(text.count(k) for k in kws)
        if hits < int(rule.get("min_hits", 1)):
            return False
    return has_cond


def step_organize(cfg, dep, log):
    work = work_dir(cfg)
    items = load_items(work)
    if not items:
        return {"ok": False, "error": "没有清单，请先执行「解析来源」"}
    rule_cfg = load_config(cfg["organize"].get("rules_file", "organize.json"))
    rules = rule_cfg.get("rules") or []
    fallback = rule_cfg.get("fallback") or "全部"
    min_chars = int(rule_cfg.get("min_chars") or 0)

    groups = {}
    skipped = 0
    for it in items:
        text = _item_text(it)
        it["chars"] = it.get("chars") or len(text)
        if text and len(text) < min_chars:
            skipped += 1
            continue
        g = fallback
        for r in rules:
            if _match_rule(it, text, r):
                g = r.get("name") or fallback
                break
        it["group"] = g
        groups.setdefault(g, []).append(it)
    save_items(work, items)

    order = [r.get("name") for r in rules if r.get("name") in groups]
    order += [g for g in groups if g not in order]

    out = ["# 整理清单", "",
           "> 任务：%s ｜ 共 %d 条 ｜ 分组 %d 个%s" % (
               cfg["task"].get("name") or "-", len(items), len(groups),
               (" ｜ 跳过太短 %d 条" % skipped) if skipped else ""), ""]
    for g in order:
        rows = sorted(groups[g], key=lambda x: x["index"])
        total_chars = sum(r.get("chars") or 0 for r in rows)
        out += ["## %s（%d 条 ｜ 约 %d 字）" % (g, len(rows), total_chars), "",
                "| 序号 | 标题 | 字数 | 文案 |", "|---:|---|---:|---|"]
        for r in rows:
            has = "✓" if (r.get("polished") or r.get("transcript")) else "—"
            out.append("| %03d | %s | %d | %s |" % (
                r["index"], (r.get("title") or "").replace("|", "/"), r.get("chars") or 0, has))
        out.append("")
    dest = work / (rule_cfg.get("inventory") or "整理清单.md")
    dest.write_text("\n".join(out) + "\n", encoding="utf-8")

    (work / "groups.json").write_text(
        json.dumps({g: [r["index"] for r in sorted(groups[g], key=lambda x: x["index"])]
                    for g in order}, ensure_ascii=False, indent=2), encoding="utf-8")
    log("整理完成：%d 条 → %d 组 → %s" % (len(items), len(groups), dest))
    return {"ok": True, "items": len(items), "groups": {g: len(v) for g, v in groups.items()},
            "out": str(dest),
            "art": {"path": str(dest), "label": "整理清单", "count": len(groups)}}


# --------------------------------------------------------------------------- #
# 步骤六：生成文件
# --------------------------------------------------------------------------- #
def step_generate(cfg, dep, log):
    work = work_dir(cfg)
    odir = out_dir(cfg)
    items = load_items(work)
    if not items:
        return {"ok": False, "error": "没有清单，请先执行「解析来源」"}
    g = load_config(cfg["generate"].get("rules_file", "generate.json"))
    mode = (g.get("mode") or "corpus").lower()
    per = (g.get("one_file_per") or "group").lower()
    fname_tpl = g.get("filename") or "{order}-{name}"
    include_toc = bool(g.get("include_toc", True))
    add_fm = bool(g.get("frontmatter", True))
    tags = g.get("tags") or []
    sections = g.get("sections") or []
    excerpt = int(g.get("excerpt_chars") or 300)
    max_chars = int(g.get("max_chars_per_file") or 0)

    readable = [it for it in items if (it.get("polished") or it.get("transcript"))]
    if not readable:
        return {"ok": False, "error": "没有可用文案，请先执行「提取文案」"}

    buckets = {}
    if per == "group":
        for it in readable:
            buckets.setdefault(it.get("group") or "全部", []).append(it)
        ordered = sorted(buckets.items(), key=lambda kv: min(x["index"] for x in kv[1]))
    elif per == "item":
        ordered = [((it.get("title") or "第%d条" % it["index"]), [it]) for it in readable]
    else:  # all
        ordered = [("全部", readable)]

    written = []
    for order, (name, rows) in enumerate(ordered, 1):
        rows = sorted(rows, key=lambda x: x["index"])
        chunks = [fname_tpl.format(order="%02d" % order, name=safe_name(name),
                                   total=len(ordered))]
        fname = safe_name("".join(chunks)) + ".md"
        body = _render(mode, name, rows, include_toc, sections, excerpt, cfg)
        if max_chars and len(body) > max_chars and len(rows) > 1:
            # 超长自动拆卷
            part = 1
            while rows:
                take, acc = [], 0
                while rows and (acc + len(_item_text(rows[0])) < max_chars or not take):
                    acc += len(_item_text(rows[0]))
                    take.append(rows.pop(0))
                sub = _render(mode, "%s（%d）" % (name, part), take, include_toc, sections, excerpt, cfg)
                fn = safe_name("%02d-%s-%d" % (order, name, part)) + ".md"
                _write_out(odir / fn, sub, add_fm, tags, cfg, name)
                written.append(fn)
                part += 1
            continue
        _write_out(odir / fname, body, add_fm, tags, cfg, name)
        written.append(fname)
    log("生成完成：%d 个文件 → %s" % (len(written), odir))
    return {"ok": True, "files": written, "out": str(odir),
            "art": {"path": str(odir), "label": "成品文件夹", "count": len(written)}}


def _render(mode, name, rows, include_toc, sections, excerpt, cfg):
    task = cfg["task"].get("name") or "-"
    total_chars = sum(len(_item_text(r)) for r in rows)
    head = ["# %s" % name, "",
            "> 任务：%s ｜ %d 条 ｜ 约 %d 字 ｜ 生成于 %s" % (
                task, len(rows), total_chars, time.strftime("%Y-%m-%d %H:%M")), ""]
    if mode == "checklist":
        lines = head + ["| 序号 | 标题 | 字数 | 文案路径 |", "|---:|---|---:|---|"]
        for r in rows:
            p = r.get("polished") or r.get("transcript") or ""
            lines.append("| %03d | %s | %d | `%s` |" % (
                r["index"], (r.get("title") or "").replace("|", "/"),
                len(_item_text(r)), p))
        return "\n".join(lines) + "\n"

    if mode == "outline":
        lines = head + ["## 使用说明", "",
                        "> 下面每一集都已附原文摘录和固定小节，小节下是【待撰写】占位。",
                        "> 提炼工作交给 AI 或人来写，工具只负责把素材摆好、编号对齐。", ""]
        for r in rows:
            text = _item_text(r).strip().replace("\n", " ")
            lines += ["## %03d. %s" % (r["index"], r.get("title") or ""),
                      "", "**原文摘录**", "", "> " + text[:excerpt] + ("…" if len(text) > excerpt else ""), ""]
            for s in sections:
                lines += ["### %s" % s, "", "【待撰写：%s】" % s, ""]
        return "\n".join(lines) + "\n"

    # corpus：原样汇编
    lines = list(head)
    if include_toc:
        lines += ["## 目录", ""] + ["- %03d %s" % (r["index"], r.get("title") or "") for r in rows] + [""]
    for r in rows:
        lines += ["## %03d. %s" % (r["index"], r.get("title") or ""), "",
                  "> 第 %d 条 ｜ %d 字" % (r["index"], len(_item_text(r))), "",
                  _item_text(r).strip(), "", "---", ""]
    return "\n".join(lines)


def _write_out(path, body, add_fm, tags, cfg, name):
    path.parent.mkdir(parents=True, exist_ok=True)
    if add_fm:
        fm = ["---", "tags: [%s]" % ", ".join(tags), "created: %s" % time.strftime("%Y-%m-%d"),
              "status: draft", "source: %s" % (cfg["task"].get("name") or "-"), "---", ""]
        body = "\n".join(fm) + body
    path.write_text(body, encoding="utf-8")


# --------------------------------------------------------------------------- #
# 步骤七：归档 Obsidian
# --------------------------------------------------------------------------- #
def step_archive(cfg, dep, log, dry_run=None):
    a = cfg["archive"]
    if dry_run is None:
        dry_run = bool(a.get("dry_run", True))
    odir = out_dir(cfg)
    files = sorted(odir.glob("*.md"))
    if not files:
        return {"ok": False, "error": "输出目录没有 md 文件，请先执行「生成文件」"}
    vault = Path(a.get("vault") or "")
    target = (a.get("target") or "").strip()
    if not target:
        return {"ok": False, "error": "未设置归档目标目录（vault 下的相对路径）"}
    dest_dir = vault / target
    trace = bool(a.get("trace", True))
    tags = a.get("tags") or []
    created = time.strftime("%Y-%m-%d")
    trace_block = ("\n\n---\n\n> [!info] 溯源\n"
                   "> 加工目录：`%s`\n> 原始文案与精校稿留在该目录，未复制进知识库。\n" % odir)

    plan = [(f, dest_dir / f.name) for f in files]
    if dry_run:
        log("[DRY-RUN] 计划写入 %d 个文件（不落盘）：" % len(plan))
        for s, d in plan:
            log("  %s → %s" % (s.name, d))
        links_ok = links_bad = 0
        if dest_dir.is_dir():
            for f in dest_dir.rglob("*.md"):
                t = f.read_text(encoding="utf-8", errors="replace").replace("\\|", "|")
                for link in re.findall(r"\[\[([^\]|#]+)", t):
                    link = link.strip().rstrip("\\")
                    ok = any((p / (link + ".md")).is_file()
                             for p in (vault, dest_dir))
                    links_ok += ok
                    links_bad += (not ok)
        log("[DRY-RUN] 目标目录现有双链：有效 %d / 失效 %d" % (links_ok, links_bad))
        return {"ok": True, "dry_run": True, "plan": len(plan),
                "links_ok": links_ok, "links_bad": links_bad,
                "art": {"path": str(dest_dir), "label": "归档目标（预览未写入）",
                        "count": len(plan)}}

    written = 0
    for s, d in plan:
        d.parent.mkdir(parents=True, exist_ok=True)
        text = s.read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        body, fm_lines = (text[m.end():], m.group(1).splitlines()) if m else (text, [])
        keep = [l for l in fm_lines if not re.match(r"^(tags|created|status|source):", l)]
        fm = ["tags: [%s]" % ", ".join(tags), "created: %s" % created,
              "status: active", "source: %s" % (cfg["task"].get("name") or "-")] + keep
        out = "---\n" + "\n".join(fm) + "\n---\n" + body.lstrip("\n").rstrip()
        if trace:
            out += trace_block
        d.write_text(out, encoding="utf-8")
        written += 1
        log("写入 %s" % d)
    log("归档完成：%d 个文件 → %s" % (written, dest_dir))
    return {"ok": True, "dry_run": False, "written": written, "target": str(dest_dir),
            "art": {"path": str(dest_dir), "label": "归档目录", "count": written}}


# --------------------------------------------------------------------------- #
# 串联
# --------------------------------------------------------------------------- #
RUNNERS = {
    "source": step_source,
    "download": step_download,
    "transcribe": step_transcribe,
    "polish": step_polish,
    "organize": step_organize,
    "generate": step_generate,
    "archive": step_archive,
}


def task_summary(cfg):
    work = work_dir(cfg)
    items = load_items(work)
    have_media = sum(1 for it in items
                     if it.get("media") and Path(it["media"]).is_file())
    have_text = sum(1 for it in items if _item_text(it))
    out = out_dir(cfg)
    return {
        "name": cfg["task"].get("name") or "未命名任务",
        "kind": (cfg["task"]["source"].get("kind") or "url"),
        "url": (cfg["task"]["source"].get("url") or "")[:200],
        "local_dir": cfg["task"]["source"].get("local_dir") or "",
        "work_dir": str(work),
        "output_dir": str(out),
        "items": len(items),
        "with_media": have_media,
        "with_text": have_text,
        "outputs": len(list(out.glob("*.md"))),
        "archive_target": (cfg["archive"].get("vault") or "") + "/" +
                          (cfg["archive"].get("target") or ""),
        "archive_enabled": bool(cfg["archive"].get("enabled")),
        "dry_run": bool(cfg["archive"].get("dry_run", True)),
    }


# --------------------------------------------------------------------------- #
# 给界面用的辅助：来源状态 / 目录检查 / 清单预览
# --------------------------------------------------------------------------- #
MEDIA_EXT_HINT = "mp4 / mov / mkv / avi / flv / webm / m4a / mp3 / wav / aac / m4v"


def scan_dir_summary(path):
    """检查路径（文件夹或视频文件，可多行）里有多少可加工的媒体文件。"""
    if not path or not str(path).strip():
        return {"ok": False, "error": "路径为空"}
    files, notes = _collect_local(path)
    if not files:
        return {"ok": False, "error": "没找到媒体文件（支持 %s）；%s"
                                      % (MEDIA_EXT_HINT, "；".join(notes[:3]) or "路径可能不存在")}
    exts = {}
    for f in files:
        exts[f.suffix.lower()] = exts.get(f.suffix.lower(), 0) + 1
    return {"ok": True, "path": str(path), "count": len(files),
            "by_ext": exts, "sample": [f.name for f in files[:5]], "notes": notes}


def source_state(cfg):
    src = cfg["task"]["source"] or {}
    work = work_dir(cfg)
    items = load_items(work)
    info = {
        "name": cfg["task"].get("name") or "",
        "kind": (src.get("kind") or "url").lower(),
        "url": src.get("url") or "",
        "local_dir": src.get("local_dir") or "",
        "items": len(items),
        "preview": [{"index": it.get("index"), "title": it.get("title"),
                     "has_media": bool(it.get("media") and Path(it["media"]).is_file()),
                     "has_text": bool(_item_text(it))}
                    for it in items[:30]],
        "media_hint": MEDIA_EXT_HINT,
        "work_dir": str(work),
    }
    if info["kind"] == "local" and info["local_dir"]:
        info["dir_check"] = scan_dir_summary(info["local_dir"])
    return info


def clear_items(cfg):
    """来源改了之后旧清单会串味：备份一次再清空。"""
    work = work_dir(cfg)
    p = items_path(work)
    if not p.is_file():
        return {"cleared": False}
    bak = work / "items.bak.json"
    try:
        bak.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
        p.unlink()
        return {"cleared": True, "backup": str(bak)}
    except Exception as e:
        return {"cleared": False, "error": str(e)}


STEP_ORDER = [s["id"] for s in STEPS]


def order_steps(step_ids):
    """按流水线依赖顺序重排，避免「提取文案」跑在「下载媒体」之前这类顺序错误。"""
    seen, out = set(), []
    for sid in STEP_ORDER:
        if sid in step_ids and sid not in seen:
            out.append(sid)
            seen.add(sid)
    for sid in step_ids:                       # 兜底：未知 id 原样附在末尾
        if sid not in seen:
            out.append(sid)
            seen.add(sid)
    return out


def run_pipeline(step_ids, log=None):
    log = log or Emitter()
    cfg = load_config()
    dep = resolve_deps(cfg, log)
    # 继承上一次的产物信息：只跑「提取文案」时，下载卡不该突然变空（用户会以为文件没了）
    results = dict(get_status().get("results") or {})
    plain = list(step_ids)
    step_ids = order_steps(plain)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    set_status(running=True, current="", results=results, stop_requested=False)
    if plain != step_ids:
        log("已按依赖顺序重排：%s → %s" % (" → ".join(plain), " → ".join(step_ids)))
    log("=== 开始执行：" + " → ".join(step_ids) + " ===")
    for sid in step_ids:
        if get_status().get("stop_requested"):
            log("收到停止请求，中止后续步骤")
            break
        meta = next((s for s in STEPS if s["id"] == sid), None)
        if not meta:
            log("未知步骤 %s，跳过" % sid)
            continue
        set_status(current=sid)
        log("── 步骤：%s ──" % meta["name"])
        try:
            r = RUNNERS[sid](cfg, dep, log)
            results[sid] = r
            set_status(results=results)
            if r.get("ok"):
                log("✓ %s 完成" % meta["name"])
            else:
                log("✗ %s 未完成：%s" % (meta["name"], r.get("error") or "见日志"))
        except Exception as e:
            import traceback
            results[sid] = {"ok": False, "error": str(e)}
            log("✗ %s 失败：%s" % (meta["name"], e))
            log(traceback.format_exc()[-800:])
            set_status(results=results)
    set_status(running=False, current="", results=results,
               last_run=time.strftime("%Y-%m-%d %H:%M:%S"))
    log("=== 全部结束 ===")
    return results
