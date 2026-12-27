# -*- coding: utf-8 -*-
"""语雀小记工具的核心模块包。

根目录只保留主入口 yuque_sync.py；本目录存放抓取、导出、上传与共享基础模块。
包被导入时把 core/ 加入 sys.path，使内部各模块始终以同一份模块对象加载。
"""
import sys
from pathlib import Path

_CORE_DIR = str(Path(__file__).resolve().parent)
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)
