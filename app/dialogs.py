#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
文件选择框（不依赖 tkinter）
==========================

嵌入式 Python 不带 tkinter，所以不能靠它弹对话框。

三层降级，哪一层能用就用哪一层：

  1. pywebview 自带的对话框（最原生，和网页界面一致）
  2. Windows 原生 API（ctypes 调 comdlg32）
  3. 命令行参数（用户自己把路径写进配置文件）

tkinter 只作为最后的兜底——它可能不存在。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

VIDEO_TYPES = [
    ("视频文件", "*.mp4;*.mov;*.mkv;*.avi;*.flv;*.ts;*.m4v;*.webm"),
    ("所有文件", "*.*"),
]

AUDIO_TYPES = [
    ("音频文件", "*.mp3;*.wav;*.m4a;*.aac;*.flac;*.ogg"),
    ("所有文件", "*.*"),
]

PROJECT_TYPES = [
    ("RefCut 工程", "*.refcut"),
    ("所有文件", "*.*"),
]


def _norm_filters(file_types):
    """统一成 (描述, 分号分隔的扩展名) 形式。"""
    out = []
    for item in (file_types or VIDEO_TYPES):
        if isinstance(item, (list, tuple)) and len(item) == 2:
            out.append((str(item[0]), str(item[1])))
    return out or VIDEO_TYPES


# ---------------------------------------------------------------- Windows 原生

def _win_dialog(kind="open", title="选择文件", file_types=None,
                initial="", save_name=""):
    """直接调 Windows 的 comdlg32，不依赖任何 GUI 框架。"""
    if sys.platform != "win32":
        return ""

    import ctypes
    from ctypes import wintypes

    filters = _norm_filters(file_types)
    # 文件类型过滤器格式：描述\0模式\0描述\0模式\0\0
    buf = []
    for desc, pat in filters:
        buf.append(desc)
        buf.append(pat.replace(";", ";"))
    filter_str = "\0".join(buf) + "\0\0"
    if filter_str.count("\0") < 4:
        filter_str = "所有文件\0*.*\0\0"

    OPEN = 0x0008 | 0x1000          # OFN_NOCHANGEDIR | OFN_PATHMUSTEXIST
    SAVE = 0x0002 | 0x0008 | 0x0004  # OFN_OVERWRITEPROMPT | ... | OFN_HIDEREADONLY
    EXPLORER = 0x00080000

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", wintypes.LPCWSTR),
            ("lpstrCustomFilter", wintypes.LPWSTR),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", wintypes.LPWSTR),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", wintypes.LPWSTR),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", wintypes.LPARAM),
            ("lpfnHook", wintypes.LPVOID),
            ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", wintypes.LPVOID),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    MAX = 4096
    file_buf = ctypes.create_unicode_buffer(MAX)
    if save_name:
        file_buf.value = save_name

    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = None
    ofn.lpstrFilter = filter_str
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.cast(file_buf, wintypes.LPWSTR)
    ofn.nMaxFile = MAX
    ofn.lpstrInitialDir = initial or None
    ofn.lpstrTitle = title
    ofn.Flags = (SAVE if kind == "save" else OPEN) | EXPLORER

    try:
        if kind == "save":
            ok = ctypes.windll.comdlg32.GetSaveFileNameW(ctypes.byref(ofn))
        else:
            ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
    except Exception:
        return ""

    return file_buf.value if ok else ""


def _win_folder(title="选择文件夹", initial=""):
    """选文件夹（Windows 原生）。"""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [
            ("hwndOwner", wintypes.HWND),
            ("pidlRoot", wintypes.LPCVOID),
            ("pszDisplayName", wintypes.LPWSTR),
            ("lpszTitle", wintypes.LPCWSTR),
            ("ulFlags", wintypes.UINT),
            ("lpfn", wintypes.LPVOID),
            ("lParam", wintypes.LPARAM),
            ("iImage", ctypes.c_int),
        ]

    BIF_RETURNONLYFSDIRS = 0x0001
    BIF_NEWDIALOGSTYLE = 0x0040

    buf = ctypes.create_unicode_buffer(MAX_PATH := 4096)
    bi = BROWSEINFOW()
    bi.hwndOwner = None
    bi.pszDisplayName = ctypes.cast(buf, wintypes.LPWSTR)
    bi.lpszTitle = title
    bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE

    try:
        pidl = ctypes.windll.shell32.SHBrowseForFolderW(ctypes.byref(bi))
        if not pidl:
            return ""
        path_buf = ctypes.create_unicode_buffer(MAX_PATH)
        ctypes.windll.shell32.SHGetPathFromIDListW(pidl, path_buf)
        ctypes.windll.ole32.CoTaskMemFree(pidl)
        return path_buf.value
    except Exception:
        return ""


# ---------------------------------------------------------------- 统一入口

def open_file(title="选择文件", file_types=None, initial=""):
    """选一个已有文件。返回路径，取消返回空串。"""
    # 1. pywebview 的对话框（如果宿主有 window）
    try:
        import webview
        w = webview.windows[0] if webview.windows else None
        if w is not None:
            res = w.create_file_dialog(
                webview.OPEN_DIALOG, allow_multiple=False,
                file_types=tuple(" ".join(t) if isinstance(t, tuple) else t
                                 for t in _norm_filters(file_types)))
            if res:
                return res[0] if isinstance(res, (list, tuple)) else str(res)
            return ""
    except Exception:
        pass

    # 2. Windows 原生
    r = _win_dialog("open", title, file_types, initial)
    if r:
        return r
    if sys.platform == "win32":
        return ""          # Windows 上原生失败就是用户取消了

    # 3. tkinter 兜底（Unix）
    try:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        p = filedialog.askopenfilename(title=title,
                                       filetypes=list(_norm_filters(file_types)))
        root.destroy()
        return p or ""
    except Exception:
        return ""


def open_files_multi(title="选择文件", file_types=None, initial=""):
    """选多个文件。"""
    try:
        import webview
        w = webview.windows[0] if webview.windows else None
        if w is not None:
            res = w.create_file_dialog(
                webview.OPEN_DIALOG, allow_multiple=True,
                file_types=tuple(" ".join(t) if isinstance(t, tuple) else t
                                 for t in _norm_filters(file_types)))
            if not res:
                return []
            return [str(x) for x in (res if isinstance(res, (list, tuple)) else [res])]
    except Exception:
        pass

    if sys.platform == "win32":
        one = _win_dialog("open", title, file_types, initial)
        return [one] if one else []

    try:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        paths = filedialog.askopenfilenames(title=title,
                                            filetypes=list(_norm_filters(file_types)))
        root.destroy()
        return list(paths or [])
    except Exception:
        return []


def save_file(title="保存", default_name="", file_types=None, initial=""):
    """选保存位置。"""
    try:
        import webview
        w = webview.windows[0] if webview.windows else None
        if w is not None:
            res = w.create_file_dialog(
                webview.SAVE_DIALOG, save_filename=default_name,
                file_types=tuple(" ".join(t) if isinstance(t, tuple) else t
                                 for t in _norm_filters(file_types)))
            if res:
                return res if isinstance(res, str) else str(res)
            return ""
    except Exception:
        pass

    r = _win_dialog("save", title, file_types, initial, default_name)
    if r:
        return r
    if sys.platform == "win32":
        return ""

    try:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        p = filedialog.asksaveasfilename(title=title,
                                         initialfile=default_name,
                                         filetypes=list(_norm_filters(file_types)))
        root.destroy()
        return p or ""
    except Exception:
        return ""


def pick_folder(title="选择文件夹", initial=""):
    """选文件夹。"""
    try:
        import webview
        w = webview.windows[0] if webview.windows else None
        if w is not None:
            res = w.create_file_dialog(webview.FOLDER_DIALOG,
                                       directory=initial or "")
            if res:
                return res[0] if isinstance(res, (list, tuple)) else str(res)
            return ""
    except Exception:
        pass

    r = _win_folder(title, initial)
    if r:
        return r
    if sys.platform == "win32":
        return ""

    try:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        p = filedialog.askdirectory(title=title, initialdir=initial or None)
        root.destroy()
        return p or ""
    except Exception:
        return ""


def error_box(title, message):
    """错误弹窗。Windows 上直接用系统消息框。"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(message)[:2000],
                                             str(title), 0x10)
            return
        except Exception:
            pass
    try:
        from tkinter import Tk, messagebox
        r = Tk()
        r.withdraw()
        messagebox.showerror(title, message)
        r.destroy()
    except Exception:
        sys.stderr.write(f"{title}: {message}\n")
