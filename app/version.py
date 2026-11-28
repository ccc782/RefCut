#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""版本信息。发布前改这里，其他地方都读它。"""

APP_NAME = "RefCut"
APP_VERSION = "1.6.1"
APP_BUILD = "20261128"
APP_PUBLISHER = "RefCut"
APP_COPYRIGHT = "© 2026 RefCut"
APP_HOMEPAGE = ""
MIN_PYTHON = (3, 9)

# 工程文件格式版本。改动工程结构时递增，旧工程要能读。
PROJECT_FORMAT = 1


def version_string():
    return f"{APP_VERSION} ({APP_BUILD})"


def about_lines():
    return [
        f"{APP_NAME} {APP_VERSION}",
        f"构建 {APP_BUILD}",
        APP_COPYRIGHT,
    ]
