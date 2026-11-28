#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双击这个文件就能打开 RefCut（开发用；正式使用请用安装包）。"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import main

main.main()
