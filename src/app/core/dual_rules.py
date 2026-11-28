# -*- coding: utf-8 -*-
"""双端共享的纯业务规则（能力契约的唯一裁决点）。

只放「桌面与手机各写一份就会漂移」的纯判断：不 import Qt / Flet，
不弹窗、不落库、不发网络请求。桌面 `app/ui/` 与手机 `src/` 都必须调用这里，
禁止在两端 UI 里另写一份同义判断。

对应能力矩阵：`docs/双端能力矩阵.md`。
新增判断先加到这里，再在两端接线；矩阵未登记不许声称「已支持」。
"""
from __future__ import annotations

import re
from typing import Iterable


def prose_ready(store, chapter_id: int) -> bool:
    """本章正文是否已写完。

    判据：整章正文块存在、内容非空、状态为「已接受 / 已锁定」。
    分批正文最终也会合并成整章块，所以只看这一处即可。
    """
    tb = store.get_chapter_prose_block(chapter_id)
    return bool(tb and (tb.get("content") or "").strip()
                and tb.get("status") in ("已接受", "已锁定"))


def chapter_todo(store, chapter: dict, *, supports_detail: bool = True) -> dict | None:
    """单章待办：返回第一件没做的事；全做完返回 None。

    规则（2026-09-05 归档幂等口径，双端统一）：
    1. 大纲没细化 → outline；
    2. 写法不是「按大纲直写」且没有任何细纲块 → detail
       （端不支持细纲时跳过，直接从章大纲写正文）；
    3. 正文没写完 → prose；
    4. 没有记忆快照（过期也算有）→ archive；
    5. 全做完 → None。

    **不能只看 chapters.status 判「完本」**：正文一篇没写时 status 仍可能是
    「有大纲」，按状态判断会直接把整本书当完成（手机 2026-11-17 前的老毛病）。

    `supports_detail=False` 只给手机端：手机不生成细纲，直接从章大纲写正文。
    """
    cid = chapter["id"]
    status = chapter.get("status") or "未规划"
    # 老数据的兜底：状态已经推进到细纲/写作/完成，说明大纲必然细化过；
    # 只有「未规划 / 有大纲」才需要看 outline_refined 标记。
    outline_done = bool(chapter.get("outline_refined")) or status in (
        "有细纲", "写作中", "已完成", "已归档", "已锁定")
    if not outline_done:
        return {"kind": "outline", "chapter": chapter}
    if (supports_detail and store.get_prose_mode() != "outline"
            and not store.list_blocks(cid)):
        return {"kind": "detail", "chapter": chapter}
    if not prose_ready(store, cid):
        return {"kind": "prose", "chapter": chapter}
    if not store.has_memory_snapshot(cid):
        return {"kind": "archive", "chapter": chapter}
    return None


def unsaved_prose_text(editor_text: str, saved_texts: Iterable[str]) -> str:
    """编辑器里的稿子相对已落库文本算不算「未存稿」。

    返回未存稿原文（保留用户输入的空白，便于暂存/提示）；以下情况返回空串：
    - 编辑器为空或全是空白；
    - 与任一已落库文本按 strip 后相等（纯空白差异不算改过）。

    两端必须用同一口径：桌面拿它决定切章暂存，手机拿它决定切章前是否拦一下。
    """
    text = editor_text or ""
    if not text.strip():
        return ""
    norm = text.strip()
    for saved in saved_texts or ():
        if norm == (saved or "").strip():
            return ""
    return text


def rewrite_locked_reason(block: dict | None) -> str:
    """正文块是否禁止改写；返回空串表示可改写。"""
    if block and block.get("status") == "已锁定":
        return "当前正文已锁定，不可改写"
    return ""


def _chapter_downstream_key(chapter: dict | None) -> str:
    """单章「是否已往下游走」的判据唯一源；返回空串表示干净。

    拆章（chapter_split_block_reason）与整卷替换（volume_replace_block_reason）
    共用这一份条件，改下游判据只改这里。key 含义：
    missing/deleted/locked/refined/status/blocks/text/batch/mem。
    """
    if not chapter:
        return "missing"
    if chapter.get("deleted"):
        return "deleted"
    if chapter.get("outline_locked"):
        return "locked"
    if chapter.get("outline_refined"):
        return "refined"
    status = str(chapter.get("status") or "未规划")
    if status not in ("未规划", "有大纲"):
        return "status"
    if int(chapter.get("block_count") or 0):
        return "blocks"
    text_count = chapter.get("text_count")
    if text_count is None:
        text_count = chapter.get("done_count") or 0
    if int(text_count or 0):
        return "text"
    if int(chapter.get("batch_count") or 0):
        return "batch"
    if int(chapter.get("mem_count") or 0) or chapter.get("mem_version") is not None:
        return "mem"
    return ""


def chapter_split_block_reason(chapter: dict | None) -> str:
    """章节能否按序号点拆章；返回空串表示可拆。

    拆章只允许「还没往下游走」的章：已锁定/已细化/已有细纲块/正文（含草稿）/
    分批工作区/记忆快照的章一律拒绝。原因由桌面卡片、store 事务与手机端共用，
    避免 UI 允许点、落库时才炸。条件判据见 _chapter_downstream_key。
    """
    key = _chapter_downstream_key(chapter)
    if key == "":
        return ""
    if key == "missing":
        return "章节不存在"
    if key == "deleted":
        return "章节已在回收站，不能拆章。"
    if key == "locked":
        return "本章大纲已锁定，不能拆章。"
    if key == "refined":
        return "本章大纲已细化，不能拆章（拆出的新章没有对应细纲，无法自动分配）。"
    status = str(chapter.get("status") or "未规划")
    if key == "status":
        return f"本章状态为「{status}」，已进入细纲/写作/归档阶段，不能拆章。"
    if key == "blocks":
        return f"本章已有 {int(chapter.get('block_count') or 0)} 个细纲块，不能拆章。"
    if key == "text":
        return "本章已有正文内容（含草稿），不能拆章。"
    if key == "batch":
        return "本章还有分批正文/改写草稿，不能拆章；请先清理分批工作区。"
    return "本章已有记忆快照（已归档），不能拆章。"


def volume_replace_block_reason(old_chapters) -> str:
    """本卷旧章能否整卷替换（重新切分=删旧章换新章）；返回空串表示可替换。

    判据与拆章同源（_chapter_downstream_key）：旧章里任何一章已往下游走
    （锁定/细化/细纲块/正文含草稿/分批工作区/记忆快照）都拒绝整卷替换——
    这是老板重切时最容易误毁的成果，真要重切先把不要的章手动删进回收站。
    返回第一条命中章的人话原因（带章序与章名）。已在回收站的章跳过不计。
    """
    for ch in old_chapters or []:
        key = _chapter_downstream_key(ch)
        if key in ("", "deleted"):
            continue
        no = ch.get("order_index")
        title = str(ch.get("title") or "").strip() or "未命名章节"
        pos = f"第{no}章「{title}」" if no else f"「{title}」"
        detail = {
            "missing": "已不存在",
            "locked": "大纲已锁定",
            "refined": "大纲已细化",
            "status": f"状态为「{ch.get('status')}」，已进入细纲/写作/归档阶段",
            "blocks": f"已有 {int(ch.get('block_count') or 0)} 个细纲块",
            "text": "已有正文内容（含草稿）",
            "batch": "还有分批正文/改写草稿",
            "mem": "已有记忆快照（已归档）",
        }.get(key, "已有下游成果")
        return (f"{pos}{detail}，不能整卷替换。确实要重切，请先把不要的章"
                f"删进回收站再重新切分；只改章内内容请用「迭代本卷切分」。")
    return ""


def volume_title_or_default(title: str | None) -> str:
    """分卷标题兜底：空白一律「未命名分卷」（两端同一口径）。"""
    return (title or "").strip() or "未命名分卷"


def volume_chapter_rule(store) -> tuple[str, int | None]:
    """读项目分卷设置 → (模板 {chapter_rule} 文本, 期望章数)。

    两端自动模式共用同一段提示词，避免「桌面要求正好 N 章、手机不设限」
    导致同一个总纲切出不同章数。`expected` 为 None 表示不设硬性章数。
    """
    mode = str(store.get_setting("volume_chapter_mode", "auto") or "auto")
    raw = str(store.get_setting("volume_chapter_count", "") or "").strip()
    expected = int(raw) if (mode == "exact" and raw.isdigit()) else None
    if expected is not None:
        return (f"本卷必须正好切分为 {expected} 章。"
                f"必须输出且仅输出 {expected} 个章节标题，不得多于或少于 {expected} 章。",
                expected)
    return "本卷章数不设硬性规定，由你根据剧情节奏与总纲篇幅自行判断。", None


def parse_volume_split(text: str, expected: int | None = None):
    """分卷切章的统一解析与门槛：返回 (chapters, err)。

    - 单章正文最短 `MIN_VOLUME_CHAPTER_CHARS`（卡掉只回标题/一小段衔接的空壳章）；
    - 指定 expected 时，实际章数必须完全一致，否则拒绝写入。
    """
    from .pipeline import MIN_VOLUME_CHAPTER_CHARS, Pipeline

    chapters, err = Pipeline.parse_volume_chapters(
        text, min_chars=MIN_VOLUME_CHAPTER_CHARS)
    if err or not chapters:
        return None, f"切章解析失败：{err or '结果为空'}"
    if expected is not None and len(chapters) != expected:
        return None, f"要求 {expected} 章，实际 {len(chapters)} 章，已拒绝写入"
    return chapters, ""


# ---------------- 书名（book_title）与总纲版次（2026-11-25） ----------------
# 这两条是双端共用的纯文本判断：桌面总纲页、手机总纲页、导出/备份/首页
# 都调这里，禁止各自再写一份「去书名号 / 第几版」的逻辑。

BOOK_TITLE_MAX = 40

# 成对书名号：只剥最外层，且必须成对
_TITLE_WRAPS = (("《", "》"), ("「", "」"), ("『", "』"),
                ("“", "”"), ("‘", "’"), ('"', '"'), ("'", "'"))

# 占位名：AI 把「方案标题」这类格式位原样写出来时，不能当书名用
_TITLE_PLACEHOLDERS = {
    "总纲", "方案", "方案标题", "候选", "候选方案", "标题", "书名",
    "未命名", "未命名作品", "无", "新书", "作品", "小说",
}
_TITLE_PLACEHOLDER_RE = re.compile(r"^方案\s*[0-9一二三四五六七八九十百千]*$")
# 结尾「第N版 / （第N版）」：版次只进版本历史，不拼进书名
_TITLE_VERSION_SUFFIX_RE = re.compile(
    r"[\s·\-—]*[（(]?\s*第\s*[0-9〇一二三四五六七八九十百千]+\s*版\s*[）)]?\s*$")
# 开头「方案一：」「书名：」这类格式前缀
_TITLE_PREFIX_RE = re.compile(r"^(?:方案\s*[0-9一二三四五六七八九十百千]*|书名)\s*[：:]\s*")
_TITLE_TAIL_PUNCT = "。！？；，、：·…—~～ \t\r\n"


def normalize_book_title(text: str | None) -> str:
    """书名归一：去装饰/书名号/版次后缀/占位名，截 40 字；实在没有就返回空串。

    调用方约定：空串 = 「这个名字不能用」，应回落到当前书名 / 项目名，
    而不是把空串或占位名写进 `meta.book_title`。
    """
    s = str(text or "").strip()
    if not s:
        return ""
    # Markdown 装饰与零宽字符
    s = s.replace("**", "").replace("`", "").replace("\u200b", "").strip()
    # 整行取自标题/列表（如「# 方案一：X」「- 书名：X」）：先摘掉行首标记，
    # 否则「# 」会挡在「方案一：」前面，前缀规则匹配不到就会被当成书名。
    s = re.sub(r"^[#>*\uFF0A\-\s]+", "", s).strip()
    # 先去掉结尾版次（「风起边城（第三版）」→「风起边城」）
    prev = None
    while s and s != prev:
        prev = s
        s = _TITLE_VERSION_SUFFIX_RE.sub("", s).strip()
    # 去开头「方案一：」「书名：」
    s = _TITLE_PREFIX_RE.sub("", s).strip()
    # 去成对外层书名号（可能套了两层）
    changed = True
    while changed and s:
        changed = False
        for left, right in _TITLE_WRAPS:
            if len(s) >= 2 and s.startswith(left) and s.endswith(right):
                s = s[len(left):-len(right)].strip()
                changed = True
                break
    # 去结尾标点（书名里不该带句号/逗号）
    s = s.rstrip(_TITLE_TAIL_PUNCT).strip()
    if not s:
        return ""
    if s in _TITLE_PLACEHOLDERS or _TITLE_PLACEHOLDER_RE.match(s):
        return ""
    return s[:BOOK_TITLE_MAX]


def synopsis_version_label(n: int) -> str:
    """总纲版次的中文标签：1→第一版，12→第十二版，>99 回落「第N版」。

    版次只用于页头徽标 / 版本历史 / 保存提示，**不拼进书名**。
    """
    try:
        num = int(n)
    except (TypeError, ValueError):
        return "第?版"
    if num <= 0 or num > 99:
        return f"第{num}版"
    digits = "零一二三四五六七八九"
    if num < 10:
        return f"第{digits[num]}版"
    if num == 10:
        return "第十版"
    tens, ones = divmod(num, 10)
    head = "十" if tens == 1 else digits[tens] + "十"
    return f"第{head}{digits[ones] if ones else ''}版"

