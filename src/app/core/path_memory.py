# -*- coding: utf-8 -*-
"""上次使用的目录记忆（按用途分键，各管各的，绝不互相串）。

老板的日常：新建项目、导出稿子、存备份，九成都在同一个文件夹里，
原生对话框每次却从系统默认位置开始，等于每次都要重新找一遍路。
这里把「上一次确认过的目录」按用途分别记进 GlobalStore，下次
直接把对话框定位过去；用户真去改了就按新的记。

设计约定（改之前先读）：
- **一个用途一个 scope**，键名 ``last_dir_<scope>``。新建项目与导出正文
  是两个 scope：新建项目换了目录，绝不能把导出目录带跑。
- 记的是**目录**，永远不记文件：选文件时取 ``dirname``。
- 只认「当前存在的绝对路径」：目录被删、移动硬盘没插、换机器还原备份，
  一律当没记过，回退调用方给的默认位置（**绝不自动往上找父目录**——
  那会把老板送到一个他没指定的地方，比不记更糟）。
- 空值 = 明确「忘掉」，用于「用户主动回到项目默认目录」的场景。
- 不进 ``GLOBAL_SETTING_DEFAULTS``：这些不是用户可调的设置项，默认值
  也是动态的（跟随项目文件夹），走 ``get_meta/set_meta`` 直存。前缀
  ``last_dir_`` 与设置键的 ``global_setting_`` 分开，谁也覆盖不了谁。
- 写失败只打印、绝不抛：记忆路径失败不能弄崩导出/新建这些主流程。

手机版不需要它：安卓的 SAF 选择器由系统自己记住位置，且是 URI 不是路径。
"""
import os

# ---------- scope（用途）清单：加新用途只在下面加一行 ----------
NEW_PROJECT = "new_project"                  # 新建项目：选项目文件夹
OPEN_PROJECT = "open_project"                # 打开已有项目
EXPORT_PROSE = "export_prose"                # 导出正文（TXT/MD/DOCX）
EXPORT_PROJECT_ZIP = "export_project_zip"    # 导出单个项目 zip
EXPORT_FULL_BACKUP = "export_full_backup"    # 导出全量备份
IMPORT_PROJECT_ZIP = "import_project_zip"    # 导入项目 zip：待导入文件所在目录
IMPORT_PROJECT_DEST = "import_project_dest"  # 导入项目 zip：目标文件夹
IMPORT_FULL_BACKUP = "import_full_backup"    # 导入全量备份：文件所在目录
PRESET_EXPORT = "preset_export"              # 导出提示词预设 json
PRESET_IMPORT = "preset_import"              # 导入分享预设 json
TAVERN_PRESET = "tavern_preset"              # 选酒馆预设 json（导入破限）
SAVE_AS_TEXT = "save_as_text"                # 日志续写结果另存为 txt

_PREFIX = "last_dir_"


def _key(scope: str) -> str:
    return _PREFIX + str(scope or "").strip()


def _store(gstore=None):
    """拿 GlobalStore：调用方给了就用它（测试/多实例），否则用进程单例。"""
    if gstore is not None:
        return gstore
    from .global_store import GlobalStore
    return GlobalStore.default()


def _dir_of(path: str) -> str:
    """把「用户选的东西」统一成目录：文件取其所在目录，去尾部斜杠。

    用 ``normpath`` 而不是 ``rstrip("\\\\/")``：后者会把根目录 ``C:\\`` 削成
    ``C:``（在 Windows 上表示「C 盘的当前目录」，是另一个地方）。
    """
    p = (path or "").strip().strip('"').strip()
    if not p:
        return ""
    try:
        p = os.path.normpath(os.path.abspath(p))
    except (OSError, ValueError):
        return ""
    if os.path.isfile(p):
        p = os.path.dirname(p)
    return p


def get_dir(scope: str, gstore=None) -> str:
    """读这个用途上次的目录；没有 / 不是绝对路径 / 目录已不存在 → 返回空串。"""
    try:
        raw = _store(gstore).get_meta(_key(scope), "")
    except Exception as e:      # 全局库损坏/被锁：当没记过，不阻断主流程
        print(f"[path_memory] 读取失败 {scope}: {type(e).__name__}: {e}")
        return ""
    v = (raw or "").strip()
    if not v or not os.path.isabs(v):
        return ""
    try:
        if not os.path.isdir(v):
            return ""           # 目录没了：不猜父目录，直接回退默认
    except OSError:
        return ""
    return v


def remember(scope: str, path: str, gstore=None) -> str:
    """记住目录（传文件则取所在目录）；``path`` 为空 = 忘掉这个用途。

    返回实际存下的目录；目录不存在时不写也不清（一次误操作不该抹掉记忆）。
    """
    try:
        gs = _store(gstore)
    except Exception as e:
        print(f"[path_memory] 全局库不可用，跳过记忆 {scope}: {type(e).__name__}: {e}")
        return ""
    if not path:
        _write(gs, scope, "")
        return ""
    d = _dir_of(path)
    if not d:
        return ""
    try:
        if not os.path.isdir(d):
            return ""
    except OSError:
        return ""
    return d if _write(gs, scope, d) else ""


def forget(scope: str, gstore=None) -> None:
    """忘掉这个用途的记忆（下次回到调用方给的默认位置）。"""
    try:
        _write(_store(gstore), scope, "")
    except Exception as e:
        print(f"[path_memory] 清除失败 {scope}: {type(e).__name__}: {e}")


def _write(gs, scope: str, value: str) -> bool:
    """写一个键；成功返回 True（失败只打印，绝不抛）。"""
    try:
        gs.set_meta(_key(scope), value)
        return True
    except Exception as e:
        print(f"[path_memory] 写入失败 {scope}: {type(e).__name__}: {e}")
        return False
