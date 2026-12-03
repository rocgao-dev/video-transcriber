#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""环境自检：把项目拷到一台新电脑后，先跑这个，看缺什么。

用法：
    双击根目录「检查环境.bat」，或在命令行执行
    python pipeline/scripts/check_env.py

退出码：0 = 可以转写；1 = 缺关键依赖（按提示补）。
"""
import importlib.util
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # 项目根目录
PIPELINE = ROOT / "pipeline"
sys.path.insert(0, str(ROOT))

OK, WARN, BAD = "[OK]", "[!]", "[X]"
lines, blockers, warns = [], [], []


def _fix_console_encoding():
    """双击运行时 stdout 是控制台。若系统设了 PYTHONUTF8=1，Python 会按 UTF-8 输出，
    而 cmd 仍按代码页（多为 936）解读 → 中文乱码。这里跟随控制台代码页重配。"""
    if not sys.stdout.isatty():
        return
    try:
        import ctypes
        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        if cp and cp != 65001:
            sys.stdout.reconfigure(encoding="cp%d" % cp, errors="replace")
            sys.stderr.reconfigure(encoding="cp%d" % cp, errors="replace")
    except Exception:
        pass


_fix_console_encoding()


def say(mark, title, detail=""):
    lines.append("%s %-22s %s" % (mark, title, detail))


def has(mod):
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


# ---------------------------------------------------------------- Python
say(OK if sys.version_info >= (3, 9) else BAD,
    "Python",
    "%d.%d.%d  (%s)" % (sys.version_info[0], sys.version_info[1], sys.version_info[2], sys.executable))
if sys.version_info < (3, 9):
    blockers.append("Python 版本过低，需要 3.9 以上：https://www.python.org/downloads/")

# ---------------------------------------------------------------- 依赖
need = [("faster_whisper", "转写引擎"), ("numpy", "数值计算")]
for mod, why in need:
    if has(mod):
        say(OK, "依赖 " + mod, why)
    else:
        say(BAD, "依赖 " + mod, "%s —— 未安装" % why)
        blockers.append("缺 %s，双击「安装依赖.bat」或执行 pip install -r requirements.txt" % mod)

if has("imageio_ffmpeg"):
    say(OK, "依赖 imageio_ffmpeg", "备用 ffmpeg 来源")
else:
    say(WARN, "依赖 imageio_ffmpeg", "未安装（仅当 bin\\ffmpeg.exe 缺失时才需要）")

if has("opencc"):
    say(OK, "依赖 opencc", "繁转简质量最佳")
else:
    say(WARN, "依赖 opencc", "未安装，将用内置字典 t2s.tsv（效果基本一致，可不装）")

if has("av"):
    say(OK, "依赖 av", "音视频解码")

# ---------------------------------------------------------------- ffmpeg
ff = ""
try:
    import transcribe as vt
    ff = vt.find_ffmpeg()
    say(OK, "ffmpeg", ff)
except Exception as e:
    say(BAD, "ffmpeg", "未找到 —— %s" % str(e).splitlines()[0])
    blockers.append("缺 ffmpeg：pip install imageio-ffmpeg（会自动带一个），或把 ffmpeg.exe 放进 bin\\")

# ---------------------------------------------------------------- 模型
model_local = ROOT / "models" / "small" / "model.bin"
if model_local.is_file():
    size_mb = round(model_local.stat().st_size / 1048576, 0)
    say(OK, "Whisper 模型", "本地 models\\small（model.bin 约 %d MB）" % size_mb)
else:
    if blockers:
        say(WARN, "Whisper 模型", "本地没有；依赖装好后首次转写会自动下载（约 465MB）")
    else:
        say(WARN, "Whisper 模型", "本地没有；首次转写会自动下载（约 465MB，需联网一次）")
        warns.append("首次转写会下载模型；无网环境请手动放置 models\\small 或设 VIDEO_TRANSCRIBER_NO_DOWNLOAD=1")

# ---------------------------------------------------------------- 联网抓取（可选）
try:
    import shutil
    node = shutil.which("node")
except Exception:
    node = None
say(OK if node else WARN, "node（仅抓取用）", node or "未安装 —— 只影响「解析来源/下载媒体」，转写不受影响")

chrome = ""
for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
          os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")):
    if os.path.isfile(c):
        chrome = c
        break
say(OK if chrome else WARN, "Chrome（仅抓取用）", chrome or "未找到 —— 只影响联网抓视频")

# ---------------------------------------------------------------- 端口与目录
port = 8770
s = socket.socket()
busy = s.connect_ex(("127.0.0.1", port)) == 0
s.close()
say(WARN if busy else OK, "端口 %d" % port, "已被占用（可能服务已在跑）" if busy else "空闲")

for sub in ("work", "output", "state"):
    d = PIPELINE / sub
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_test"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        say(OK, "目录可写 " + sub, str(d))
    except Exception as e:
        say(BAD, "目录可写 " + sub, "不可写：%s" % e)
        blockers.append("目录 %s 不可写，检查权限或换安装位置" % d)

cfg = PIPELINE / "config" / "config.json"
say(OK if cfg.is_file() else WARN, "本机配置",
    "已存在" if cfg.is_file() else "还没有，首次启动会用默认值，界面里改设置会自动生成")

# ---------------------------------------------------------------- 汇总
print("\n".join(lines))
print()
if blockers:
    print("结论：还不能转写，先解决下面 %d 项：" % len(blockers))
    for i, b in enumerate(blockers, 1):
        print("  %d. %s" % (i, b))
    sys.exit(1)
print("结论：可以转写。")
if warns:
    print("注意：")
    for w in warns:
        print("  - " + w)
if not node or not chrome:
    print("说明：node / Chrome 只用于联网抓取抖音；用「本地视频」方式加工不需要它们。")
print("启动：双击「启动流水线-无窗口.bat」")
sys.exit(0)
