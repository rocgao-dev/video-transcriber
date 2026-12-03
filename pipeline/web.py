# -*- coding: utf-8 -*-
"""流水线本地网页控制台（HTTP 层）。

业务逻辑全部在 engine.py；本文件只做 API 路由 + 静态页面 + 启动/停止。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E  # noqa: E402

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html")
_state_lock = threading.Lock()

SECTIONS = {
    "config": "config.json",
    "organize": "organize.json",
    "generate": "generate.json",
    "polish": "polish_rules.json",
}


def _run_async(step_ids):
    def worker():
        with _state_lock:
            try:
                E.run_pipeline(step_ids)
            except Exception as e:  # 兜底：任何异常都不能把 running 卡死
                E.Emitter()("流水线异常终止：%s" % e)
                E.set_status(running=False, current="")

    threading.Thread(target=worker, daemon=True).start()


PICK_SCRIPT = r"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)
root.update()
{probe}
p = filedialog.askdirectory(title="选择视频所在的文件夹")
print(p or "")
root.destroy()
"""

# 自检用：只开一个 1.2 秒的小窗，不弹选择框（验证这台机器能不能弹 GUI）
PICK_PROBE = """
root.deiconify()
root.title("选择框自检（1 秒后自动关闭）")
root.geometry("320x110")
root.after(1200, root.destroy)
root.mainloop()
print("PROBE_OK")
sys.exit(0)
"""


def pick_folder(probe=False):
    """弹出系统文件夹选择框（本地服务，窗口就在本机桌面）。

    放在独立子进程里跑：tkinter 不能在 HTTP 工作线程里做主循环。
    """
    try:
        import tkinter  # noqa: F401
    except Exception:
        return {"ok": False, "error": "当前 Python 没有 tkinter，无法弹出选择框；"
                                      "请直接把文件夹路径粘贴到输入框"}
    try:
        script = PICK_SCRIPT.replace("{probe}", PICK_PROBE if probe else "")
        r = subprocess.run([sys.executable, "-c", script],
                           capture_output=True, timeout=900,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        if probe:
            return {"ok": out.endswith("PROBE_OK"), "probe": True,
                    "out": out, "err": (r.stderr or b"").decode("utf-8", "replace")[-300:]}
        if not out and r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            return {"ok": False, "error": (err[:300] or "选择框未能打开")}
        return {"ok": True, "path": out, "cancelled": not out}
    except Exception as e:
        return {"ok": False, "error": str(e)}


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoPipeline/2.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _text(self, text, ctype="text/html; charset=utf-8", code=200):
        data = text.encode("utf-8") if isinstance(text, str) else text
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # 页面是本地单文件、改完就该立刻看到；不缓存，省得用户还跑着旧界面
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            with open(PAGE, "r", encoding="utf-8") as f:
                self._text(f.read())
            return
        if u.path == "/health":
            self._json({"ok": True, "name": "视频合集加工流水线"})
            return
        if u.path == "/api/steps":
            self._json({"steps": E.STEPS})
            return
        if u.path == "/api/status":
            st = E.get_status()
            st["steps"] = E.STEPS
            try:
                st["task"] = E.task_summary(E.load_config())
            except Exception as e:
                st["task"] = {"error": str(e)}
            self._json(st)
            return
        if u.path == "/api/source":
            try:
                self._json(E.source_state(E.load_config()))
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
            return
        if u.path == "/api/config":
            out = {}
            for key, fn in SECTIONS.items():
                try:
                    out[key] = E.load_config(fn)
                except Exception as e:
                    out[key] = {"_error": str(e)}
            self._json(out)
            return
        if u.path == "/api/models":
            try:
                self._json(E.models_info(E.load_config()))
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
            return
        if u.path == "/api/log":
            n = int((q.get("n") or ["600"])[0])
            self._json({"lines": E.read_log_lines(n)})
            return
        self._text("not found", ctype="text/plain; charset=utf-8", code=404)

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            payload = {}

        if u.path == "/api/run":
            ids = payload.get("steps") or [s["id"] for s in E.STEPS]
            valid = {s["id"] for s in E.STEPS}
            ids = [x for x in ids if x in valid]
            if not ids:
                self._json({"ok": False, "error": "没有可运行的步骤"}, 400)
                return
            ids = E.order_steps(ids)          # 按依赖顺序，防止文案类步骤跑在下载之前
            st = E.get_status()
            if st.get("running"):
                self._json({"ok": False, "error": "已有任务在运行，请等它结束或先停止"}, 409)
                return
            E.set_status(running=True, current="", stop_requested=False)
            _run_async(ids)
            self._json({"ok": True, "steps": ids})
            return

        if u.path == "/api/source":
            cfg = E.load_config()
            src = cfg["task"].setdefault("source", {})
            old = (src.get("kind"), src.get("url"), src.get("local_dir"))
            if "kind" in payload:
                src["kind"] = "local" if str(payload["kind"]).lower() == "local" else "url"
            if "url" in payload:
                src["url"] = str(payload.get("url") or "").strip()
            if "local_dir" in payload:
                src["local_dir"] = str(payload.get("local_dir") or "").strip()
            if "name" in payload:
                cfg["task"]["name"] = str(payload.get("name") or "").strip() or "未命名任务"
            E.save_config("config.json", cfg)
            new = (src.get("kind"), src.get("url"), src.get("local_dir"))
            changed = old != new
            res = {"ok": True, "changed": changed}
            if changed:
                # 来源换了，旧清单不能留着，否则下一步会加工错内容
                res.update(E.clear_items(cfg))
                E.set_status(results={})      # 产物信息也一并清掉，别显示上一个任务的路径
            self._json(res)
            return

        if u.path == "/api/check-dir":
            self._json(E.scan_dir_summary(payload.get("path")))
            return

        if u.path == "/api/pick-dir":
            self._json(pick_folder(probe=bool(payload.get("probe"))))
            return

        if u.path == "/api/open-dir":
            # 打开某步骤的产物位置：目录直接打开，文件定位并选中
            raw = str(payload.get("path") or "").strip()
            if not raw:
                self._json({"ok": False, "error": "路径为空"}, 400)
                return
            p = os.path.abspath(raw)
            if not os.path.exists(p):
                self._json({"ok": False, "error": "路径不存在：%s" % p})
                return
            try:
                if os.path.isdir(p):
                    os.startfile(p)                                   # noqa: S606
                else:
                    subprocess.Popen('explorer /select,"%s"' % p)
                self._json({"ok": True, "path": p})
            except Exception as e:
                self._json({"ok": False, "error": "打开失败：%s" % e})
            return

        if u.path == "/api/stop":
            E.set_status(stop_requested=True)
            self._json({"ok": True, "msg": "已请求停止，将在当前步骤结束后生效"})
            return

        if u.path == "/api/reset":
            E.set_status(running=False, current="", results={}, stop_requested=False,
                         last_run="")
            try:
                if os.path.exists(E.LOG_FILE):
                    open(E.LOG_FILE, "w", encoding="utf-8").close()
            except Exception:
                pass
            self._json({"ok": True})
            return

        if u.path == "/api/config":
            section = payload.get("section")
            data = payload.get("data")
            name = SECTIONS.get(section)
            if not name or data is None:
                self._json({"ok": False, "error": "未知配置段"}, 400)
                return
            E.save_config(name, data)
            self._json({"ok": True, "saved": name})
            return

        if u.path == "/api/model":
            # 切转写模型：只改 transcribe.model_size，不碰其它字段。
            # 正在跑任务时也允许改——当前这轮用的是启动时读的配置，改动下一轮生效，
            # 这样用户不会点了没反应、还得等跑完。
            size = str(payload.get("size") or "").strip()
            info = E.models_info(E.load_config())
            if size and size not in {o["size"] for o in info["options"]}:
                self._json({"ok": False, "error": "未知模型：%s" % size}, 400)
                return
            cfg = E.load_config()
            if size:
                cfg.setdefault("transcribe", {})["model_size"] = size
            if payload.get("clear_explicit"):
                cfg.setdefault("deps", {})["model"] = ""
            E.save_config("config.json", cfg)
            self._json({"ok": True, **E.models_info(cfg)})
            return

        if u.path == "/api/archive-mode":
            dry = bool(payload.get("dry_run", True))
            cfg = E.load_config()
            cfg["archive"]["dry_run"] = dry
            cfg["archive"]["enabled"] = True
            E.save_config("config.json", cfg)
            if E.get_status().get("running"):
                self._json({"ok": False, "error": "已有任务在运行"}, 409)
                return
            E.set_status(running=True, current="", stop_requested=False)
            _run_async(["archive"])
            self._json({"ok": True, "dry_run": dry})
            return

        self._text("not found", ctype="text/plain; charset=utf-8", code=404)


def make_server(port):
    for p in range(port, port + 60):
        try:
            return ThreadingHTTPServer(("127.0.0.1", p), Handler), p
        except OSError:
            continue
    raise SystemExit("找不到可用端口")


def main(argv=None):
    # pythonw.exe（无窗口启动）下 sys.stdout / sys.stderr 是 None，print 会直接崩。
    # 这里兜底重定向到日志文件，保证「后台无窗口运行」可靠。
    if sys.stdout is None or sys.stderr is None:
        try:
            E.STATE_DIR.mkdir(parents=True, exist_ok=True)
            _logf = open(E.STATE_DIR / "web.out", "a", encoding="utf-8", buffering=1)
        except Exception:
            _logf = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or _logf
        sys.stderr = sys.stderr or _logf

    cfg = E.load_config()
    ap = argparse.ArgumentParser(description="视频合集加工流水线")
    ap.add_argument("--port", type=int, default=int(cfg["deps"].get("server_port", 8770)))
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)

    # 控制台是 GBK 代码页时不能强写 UTF-8；跟随 GetConsoleOutputCP
    _enc = None
    try:
        if sys.stdout.isatty():
            import ctypes
            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            _enc = ("cp%d" % cp) if cp else ("gbk" if os.name == "nt" else None)
    except Exception:
        _enc = "gbk" if os.name == "nt" else None
    for _s in (sys.stdout, sys.stderr):
        try:
            if _enc:
                _s.reconfigure(encoding=_enc, errors="replace")
            else:
                _s.reconfigure(errors="replace")
        except Exception:
            pass

    # 上次异常退出可能留下 running=true 死锁，启动时清掉
    E.set_status(running=False, current="", stop_requested=False)

    srv, port = make_server(a.port)
    url = "http://127.0.0.1:%d/" % port
    print("流水线控制台：%s" % url, flush=True)
    if not a.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
