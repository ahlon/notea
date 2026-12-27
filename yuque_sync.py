#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""兼容入口脚本：与 `yuque-notes` 全局命令、`python3 -m yuque_notes_helper` 完全等价。

保留本文件是为了兼容原有习惯（python3 yuque_sync.py ...）。
所有命令行参数与子命令都只在 yuque_notes_helper/cli.py 中定义。
"""
import sys
from pathlib import Path

# 支持从任意工作目录直接执行 python3 /path/to/yuque_sync.py
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from yuque_notes_helper.cli import main

if __name__ == "__main__":
    sys.exit(main())
