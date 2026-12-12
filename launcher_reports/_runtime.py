# -*- coding: utf-8 -*-
"""运行时注入：报告模块需要知道启动器目录，但不能反向 import launcher.py（会循环）。

launcher.py 在启动时调用 set_launcher_dir(LAUNCHER_DIR) 注入一次即可。
"""

import os

_LAUNCHER_DIR = ""


def set_launcher_dir(path):
    """launcher.py 调用：告诉本模块启动器所在目录（报告的落点）。"""
    global _LAUNCHER_DIR
    _LAUNCHER_DIR = os.path.abspath(path or "")


def launcer_dir():
    """启动器目录；未注入时退回到当前工作目录。"""
    return _LAUNCHER_DIR or os.getcwd()


# 兼容拼写（早期笔误）
launcher_dir = launcer_dir
