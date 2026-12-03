# -*- coding: utf-8 -*-
"""把 OpenCC 的繁→简字典打包进项目，让转写在任意 Python 解释器下都能转简体。

数据来源：opencc-python-reimplemented 的 TSPhrases.txt + TSCharacters.txt
（TS = Traditional → Simplified；不要用 ST，那是简体转繁体）
输出：pipeline/data/t2s.tsv（UTF-8，每行 `繁体<TAB>简体`，词组在前、单字在后）

用法（只需在装了 opencc 的环境跑一次）：
    python pipeline/scripts/build_t2s_dict.py
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "data", "t2s.tsv")

try:
    import opencc  # noqa: F401
except ImportError:
    sys.exit("需要先安装 opencc-python-reimplemented：pip install opencc-python-reimplemented")

DICT_DIR = os.path.join(os.path.dirname(opencc.__file__), "dictionary")


def read_pairs(name):
    """OpenCC 字典行格式：`key<TAB>val1 val2 ...`，取第一个候选。"""
    path = os.path.join(DICT_DIR, name)
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or "\t" not in line:
                continue
            k, v = line.split("\t", 1)
            v = v.split(" ")[0].strip()
            if k and v and k != v:
                out.append((k, v))
    return out


def main():
    pairs = {}
    for name in ("TSPhrases.txt", "TSCharacters.txt"):
        for k, v in read_pairs(name):
            pairs.setdefault(k, v)          # 词组先入，单字不覆盖

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("# OpenCC 繁→简字典（TSPhrases + TSCharacters），生成脚本 pipeline/scripts/build_t2s_dict.py\n")
        for k, v in sorted(pairs.items(), key=lambda x: (-len(x[0]), x[0])):
            f.write("%s\t%s\n" % (k, v))

    print("written %s：%d 条，%.0f KB" % (OUT, len(pairs), os.path.getsize(OUT) / 1024))


if __name__ == "__main__":
    main()
