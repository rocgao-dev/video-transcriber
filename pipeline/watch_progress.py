# -*- coding: utf-8 -*-
"""后台监控：每 30 秒采样一次流水线进度与浏览器页面状态，异常写告警。只读取，不改任务。"""
import json, os, time, glob, urllib.request
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "state")
WORK = os.path.join(BASE, "work")
LOG = os.path.join(STATE, "watch.log")
STATUS_URL = "http://127.0.0.1:8770/api/status"
CDP_URL = "http://127.0.0.1:9222/json/list"
INTERVAL = 30

def log(line):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now():%H:%M:%S}] {line}\n")

def status():
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=3) as r:
            return json.load(r)
    except Exception:
        return None

def page():
    try:
        with urllib.request.urlopen(CDP_URL, timeout=3) as r:
            tabs = json.load(r)
        for t in tabs:
            if t.get("type") == "page" and "douyin.com" in t.get("url", ""):
                return t.get("title", "")[:50]
        return "NO_DOUYIN_TAB"
    except Exception:
        return "CDP_DOWN"

def counts():
    v = len(glob.glob(os.path.join(WORK, "videos", "*.mp4")))
    t = len(glob.glob(os.path.join(WORK, "transcripts", "*.txt")))
    try:
        items = len(json.load(open(os.path.join(WORK, "items.json"), encoding="utf-8")))
    except Exception:
        items = -1
    return v, t, items

def main():
    log("=== 监控启动 ===")
    last_v, last_t = -1, -1
    stalled = 0
    warned_captcha = False
    while True:
        s = status()
        v, t, items = counts()
        ptitle = page()
        if s is None:
            log(f"服务不可达 | 视频{v} 逐字稿{t}/{items}")
            time.sleep(INTERVAL)
            continue
        cur = s.get("current") or "-"
        running = s.get("running")
        results = s.get("results", {})
        d = results.get("download", {})
        tr = results.get("transcribe", {})
        log(f"running={running} 步骤={cur} | 视频{v} 逐字稿{t}/{items} | "
            f"下载{d.get('have', 0)}/{d.get('total', 0)} 失败{d.get('missing', 0)} | 页面={ptitle}")

        if "验证码" in ptitle and not warned_captcha:
            log("!!! 告警：页面变成验证码中间页，下载大概率会失败")
            warned_captcha = True
        elif "验证码" not in ptitle:
            warned_captcha = False

        if running:
            if v == last_v and t == last_t:
                stalled += 1
                if stalled >= 10:  # 5 分钟无新增
                    log(f"!!! 告警：连续 {stalled * INTERVAL}s 无新增，可能卡住（当前步骤={cur}）")
            else:
                stalled = 0
            last_v, last_t = v, t
        else:
            log(f"=== 任务结束 running=False | 最终 视频{v} 逐字稿{t}/{items} ===")
            for k, val in results.items():
                log(f"结果 {k}: ok={val.get('ok')} err={str(val.get('error', ''))[:120]}")
            break
        time.sleep(INTERVAL)

if __name__ == "__main__":
    main()
