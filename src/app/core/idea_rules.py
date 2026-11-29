# -*- coding: utf-8 -*-
"""点子工作台 · 纯逻辑层（2026-11-24；2026-11-26 改成「先找坑、再填坑」）。

定位：总纲「评审会」模式里所有**不含界面、不落库、不发网络**的判断都放这里，
桌面 `app/ui/idea_*` 与（将来的）手机页只负责展示与收集。与 `dual_rules.py`
同级约束：**不 import Qt / Flet**（可以 import 同层的纯逻辑模块）。

链路（2026-11-26 起）：底稿总纲
→ **找坑**：先诊断「哪里只有结论（薄）、哪里站不住（理）、哪里太顺（平）」，
  由老板勾选（最多 6 个）——这一步解决「模型一上来就加人物加规则」
→ 各路模型只对着被勾选的坑各提填法（带坑号/方向/效果/自报类型）
→ 汇总官按坑收口、复核「是不是在另起一条线」（三问 + X 行）
→ 老板勾选 → 总纲模型按坑增量重写 → **逐坑验收**（段落变长/关键词/3 步递进）
→ 就地落库。

四条不能破的红线（写在这里是为了让后续改这个模块的人先看到）：
1. **底稿绝不丢内容**：解析/合并只做「按段落增量替换」，任何拿不准的形态一律拒绝，
   宁可让老板重试，也不把总纲写残（`compose_rewrite` + `check_base_intact`）。
2. **点子要具体到能用，但不替作者写正文**：场景、手段、道具这一层都算点子
   （2026-11-25 老板拍板）；只有「第几章/对白/分镜」这类章节级安排降为提醒
   （warn，不作废卡片）。点子 = 把一个坑填成具体可写的内容。
3. **不生成客观新颖分**：历史查重只产出「签名相同 / 文字相似 X% / 用过 N 次」
   这类**相对陈述**，全库没有 novelty 分、没有百分制（模型无法客观判定新颖度）。
4. **坑只能挂在底稿原句上**：找坑出的每个坑都带一句底稿原文，程序逐字核对；
   对不上打黄标但不删（作者可以自己改）。这是「不许另起一条线」的第一道限制。

依赖策略：`Pipeline` / `iter_review` / `reasoning` / `task_templates` 全部**函数内
延迟导入**——`iter_review` 顶层就 `from .pipeline import Pipeline`，顶层互相导入会成环。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from functools import lru_cache

# 默认上下文口径（与 assembler / api 保持一致，测试会断言两边相等）
DEFAULT_TOKEN_RATIO = 0.75
DEFAULT_RESERVE_RATIO = 0.75
DEFAULT_CONTEXT_LENGTH = 1_000_000

# =====================================================================
# 受控词表
# =====================================================================

# 路线：点子「管哪一类事」。多官分配路线是防趋同的主要手段。
LANES = ("机制", "结构", "人物关系", "结局走向", "世界规则", "节奏")

# 与底稿的关系：强化（在同一段里加强）/ 替换（换掉那段的做法）/ 新增（在那段里加内容）
# 「新增」**不是加卷**——加卷会打穿分卷表同步，工作台明确不做（见 docs 模块总览）。
RELATIONS = ("强化", "替换", "新增")

# 点子粒度（2026-11-25）：总纲=改设定/结构；情节=加事件线/反转；素材=具体场景/手段/道具。
# 认不出或没写 → 总纲（不因一个词废掉整张卡）。
LEVELS = ("总纲", "情节", "素材")

# ---- 坑（2026-11-26「找坑 → 填坑」）-------------------------------------
# 三道诊断出来的坑类型 + 作者手写的「用户指定」。只认这几个字（认不出按薄处处理，
# 宁可多挖一处，也不因一个标签把整条坑丢掉）。
# 「用户指定」（2026-11-29 老板纠正）：旧词「你指定」的「你」在提示词里会被模型
# 读成它自己——坑明明是作者指定的，模型却以为是 AI 指定。新词「用户指定」无歧义；
# 旧词作为别名保留归一（旧批次数据、模型旧习惯都自动迁到新词，不用迁移脚本）。
PIT_KINDS = ("薄", "理", "平", "用户指定")
_PIT_KIND_ALIASES = {
    "薄": "薄", "薄处": "薄", "薄点": "薄", "薄的地方": "薄", "单薄": "薄",
    "缺": "薄", "空": "薄", "概括": "薄",
    "理": "理", "不合理": "理", "逻辑": "理", "站不住": "理", "漏洞": "理", "矛盾": "理",
    "平": "平", "平庸": "平", "俗": "平", "平顺": "平", "太顺": "平", "俗套": "平",
    "用户指定": "用户指定", "你指定": "用户指定", "指定": "用户指定",
    "作者指定": "用户指定", "自定义": "用户指定",
}
MAX_PITS = 8              # 一波最多 8 个坑（再多预算就散了）
MAX_CHECKED_PITS = 6      # 一次最多挖 6 个（剩下的留到下一波）
PIT_DIRS_MIN = 3          # 每个坑至少 3 个方向
PIT_DIRS_MAX = 6

# 卡片自报的填法类型：深挖（把一句展开）/ 修补（改逻辑）/ 加线（在平庸坑上加巧线）
CARD_KINDS = ("深挖", "修补", "加线")

# 疑似加线的本地关键词（2026-11-26）：只提醒、不作废——「其实」这类词在正常行文里
# 也会出现，真正的判据是汇总官的三问 + 作者自己看。
ADDLINE_KEYWORDS = ("新角色", "新人物", "其实是", "奸细", "卧底", "内鬼", "内奸",
                    "细作", "叛徒", "新支线", "新增人物", "新增角色")

# 字段长度上限（字符）。超过 = error，不静默截断（截断会把意思剪坏）。
FIELD_LIMITS = {
    "title": 24,
    "one_line": 60,
    "why": 80,
    "change": 120,
    "mechanism": 320,
    "body": 500,
    "cost": 60,
    "device": 20,
}

# 机制族签名的受控三词：动词 / 作用对象 / 代价。**不含装置名**——
# 装置每本书都不同，带进签名会让跨书命中率恒为 0（历史库等于白建）。
FACET_VERBS = ("揭示", "隐藏", "交换", "剥夺", "强制", "禁止",
               "反转", "重复", "绑定", "继承", "计时", "预支")
FACET_TARGETS = ("记忆", "身份", "情感", "寿命", "时间", "语言",
                 "因果", "能力", "关系", "空间", "财物", "秘密")
FACET_COSTS = ("痛苦", "遗忘", "暴露", "加速", "不可逆", "传染", "衰减", "转移")

_FACET_TABLE = {
    "verb": FACET_VERBS,
    "target": FACET_TARGETS,
    "cost": FACET_COSTS,
}

# 中英/近义 → 标准词（归一后进签名，保证不同模型的措辞能对上）
#
# **必须按项分开**（2026-11-24 修）：同一个英文词在不同项里意思不同——reveal/expose
# 作动词是「揭示」，作代价是「暴露」；bond 作动词是「绑定」，作对象是「关系」。
# 摊平成一张表时后写的覆盖前写的（pyflakes 报 dictionary key repeated），
# 结果是 verb="reveal" 被归一成「暴露」→ 不在 FACET_VERBS 里 → 该项留空 →
# sig_core 整条为空，查重静默退化成字面比对。
_FACET_ALIASES = {
    "verb": {
        "揭示": "揭示", "揭穿": "揭示", "揭发": "揭示", "暴露真相": "揭示", "公开": "揭示",
        "reveal": "揭示", "expose": "揭示", "uncover": "揭示",
        "隐藏": "隐藏", "掩盖": "隐藏", "掩藏": "隐藏", "藏起": "隐藏",
        "hide": "隐藏", "conceal": "隐藏",
        "交换": "交换", "交易": "交换", "互换": "交换", "对换": "交换",
        "swap": "交换", "exchange": "交换", "trade": "交换",
        "剥夺": "剥夺", "夺走": "剥夺", "没收": "剥夺", "抽走": "剥夺",
        "deprive": "剥夺", "strip": "剥夺", "takeaway": "剥夺",
        "强制": "强制", "强迫": "强制", "逼迫": "强制",
        "enforce": "强制", "force": "强制", "compel": "强制",
        "禁止": "禁止", "禁用": "禁止", "不许": "禁止",
        "forbid": "禁止", "ban": "禁止", "prohibit": "禁止",
        "反转": "反转", "逆转": "反转", "翻盘": "反转",
        "invert": "反转", "reverse": "反转", "twist": "反转",
        "重复": "重复", "循环": "重复", "重演": "重复", "轮回": "重复",
        "repeat": "重复", "loop": "重复", "cycle": "重复",
        "绑定": "绑定", "捆住": "绑定", "挂钩": "绑定",
        "bind": "绑定", "bond": "绑定", "link": "绑定",
        "继承": "继承", "传承": "继承", "接续": "继承",
        "inherit": "继承", "succeed": "继承",
        "计时": "计时", "倒计时": "计时", "限时": "计时",
        "timer": "计时", "countdown": "计时", "deadline": "计时",
        "预支": "预支", "透支": "预支", "提前取用": "预支",
        "advance": "预支", "borrow": "预支", "prepay": "预支",
    },
    "target": {
        "记忆": "记忆", "回忆": "记忆", "memory": "记忆",
        "身份": "身份", "人格": "身份", "identity": "身份",
        "情感": "情感", "感情": "情感", "情绪": "情感", "emotion": "情感",
        "feeling": "情感",
        "寿命": "寿命", "阳寿": "寿命", "lifespan": "寿命", "lifeforce": "寿命",
        "时间": "时间", "time": "时间",
        "语言": "语言", "说话": "语言", "language": "语言", "speech": "语言",
        "因果": "因果", "命运": "因果", "causality": "因果", "fate": "因果",
        "能力": "能力", "力量": "能力", "异能": "能力", "ability": "能力",
        "power": "能力",
        "关系": "关系", "人际": "关系", "relationship": "关系", "bond": "关系",
        "空间": "空间", "地点": "空间", "space": "空间", "location": "空间",
        "财物": "财物", "金钱": "财物", "财富": "财物", "money": "财物",
        "wealth": "财物",
        "秘密": "秘密", "真相": "秘密", "secret": "秘密", "truth": "秘密",
    },
    "cost": {
        "痛苦": "痛苦", "疼": "痛苦", "pain": "痛苦", "suffering": "痛苦",
        "遗忘": "遗忘", "失去记忆": "遗忘", "forget": "遗忘", "amnesia": "遗忘",
        "暴露": "暴露", "被发现": "暴露", "expose": "暴露", "reveal": "暴露",
        "加速": "加速", "加快": "加速", "accelerate": "加速", "speed": "加速",
        "不可逆": "不可逆", "无法挽回": "不可逆", "irreversible": "不可逆",
        "permanent": "不可逆",
        "传染": "传染", "扩散": "传染", "contagion": "传染", "spread": "传染",
        "衰减": "衰减", "递减": "衰减", "变弱": "衰减", "decay": "衰减",
        "decrease": "衰减",
        "转移": "转移", "转移到别人": "转移", "transfer": "转移", "shift": "转移",
    },
}

# =====================================================================
# 字段键名别名（不同模型的口音）
# =====================================================================

_KEY_ALIASES = {
    "title": ("title", "标题", "名称", "名字", "name", "点子名", "点子名称"),
    "one_line": ("one_line", "oneline", "一句话", "一句话玩法", "一句话概括",
                 "简介", "简述", "摘要", "梗概"),
    "why": ("why", "体验", "读者体验", "为什么好玩", "好玩在哪", "爽点", "看点"),
    "change": ("change", "改动", "改变了什么", "改变", "变化点", "改变了底稿什么",
               "改动点", "与底稿的区别"),
    "mechanism": ("mechanism", "机制", "怎么落地", "玩法", "做法", "落地",
                  "实现方式", "运行机制", "具体机制"),
    "cost": ("cost", "代价", "风险", "副作用", "成本", "代价与风险"),
    "lane": ("lane", "路线", "方向", "类型", "类别", "所属路线"),
    "scope": ("scope", "作用面", "作用范围", "位置", "作用位置", "落点", "改哪里"),
    "relation": ("relation", "关系", "方式", "处理", "改法", "处理方式", "与底稿关系"),
    "device": ("device", "装置", "中央装置", "核心装置", "核心设定"),
    "facets": ("facets", "三词", "要素", "结构", "机制要素", "三要素", "结构要素"),
    "body": ("body", "内容", "正文", "具体", "具体做法", "点子内容", "描述", "说明",
             "detail", "description"),
    "tags": ("tags", "tag", "标签", "关键词"),
    "level": ("level", "层级", "粒度", "层次", "点子层级"),
}


def _norm_key(key) -> str:
    """键名归一：小写 + 去空白/下划线/连字符/冒号（比较用）。"""
    s = str(key or "").strip().lower()
    for ch in ("_", "-", " ", "\t", "：", ":", "·"):
        s = s.replace(ch, "")
    return s


_KEY_LOOKUP: dict[str, str] = {}
for _std, _names in _KEY_ALIASES.items():
    for _n in _names:
        _KEY_LOOKUP[_norm_key(_n)] = _std

# 坑相关字段（2026-11-26）**不进 `_KEY_LOOKUP`**：`lane` 已经占了「方向」「类型」
# 两个词，抢过来会让旧卡（「类型：机制」）被当成本次填法类型，历史签名跟着错。
# 这里单独扫一遍：只在卡片里没有 dir/kind 时补，旧字段照旧生效。
_PIT_KEY_ALIASES = {
    "pit": ("pit", "坑号", "坑", "槽位", "坑位"),
    "dir": ("dir", "dirs", "方向", "填法方向", "填坑方向", "走向"),
    "gain": ("gain", "效果", "收益", "多出什么", "多出什么效果", "读者多得到什么"),
    "kind": ("kind", "填法", "填法类型", "点子类型", "pitkind"),
}
_PIT_LOOKUP: dict[str, str] = {}
for _pstd, _pnames in _PIT_KEY_ALIASES.items():
    for _pn in _pnames:
        _PIT_LOOKUP[_norm_key(_pn)] = _pstd

# =====================================================================
# 默认配置
# =====================================================================


# 2026-11-27：旧版流水线（多路并发 / 汇总官 / 每坑 N 条 / 禁用套路 / 报账）
# 已整体删除，这里只留群聊仍在读的两项。旧配置里多出来的键读进来直接丢弃。
DEFAULT_WORKBENCH = {
    "rewrite_profile_id": 0,     # 0 = 走 synopsis 角色路由（吸收重写用）
    "reuse_warn": 3,             # 同一机制用过几次开始红标提醒
}

# 章节级细节：点子不该管到这一层。注意**「第N卷」不拦**（那是结构层，合法）。
_CHAPTER_DETAIL_RE = re.compile(
    r"第\s*[0-9０-９一二三四五六七八九十百千]+\s*章|本章|章末|章尾|下一章|上一章"
    r"|对白|台词|分镜|细纲|逐字稿|[①②③④⑤⑥⑦⑧⑨]")
# 「第N卷」单独识别，用于把它们从 chapter_detail 判定里排除（防误伤）
_VOLUME_REF_RE = re.compile(r"第\s*[0-9０-９一二三四五六七八九十百千]+\s*卷")

# 空话词：出现 ≥3 次算 warn（不是 error——空话多的卡可能仍有好机制）
_VAGUE_WORDS = ("更加", "更有张力", "更立体", "更深刻", "更丰满", "深化",
                "升华", "更具冲击力", "更有层次")

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


# =====================================================================
# 基础归一
# =====================================================================

def cn_to_int(raw) -> int:
    """中文/阿拉伯数字 → int（「一」「十一」「二十一」「3」）。认不出返回 0。"""
    s = str(raw or "").strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    s = s.replace("０", "0").replace("１", "1").replace("２", "2").replace("３", "3")
    s = s.replace("４", "4").replace("５", "5").replace("６", "6").replace("７", "7")
    s = s.replace("８", "8").replace("９", "9")
    if s.isdigit():
        return int(s)
    if s in _CN_NUM:
        return _CN_NUM[s]
    # 十一 ~ 九十九
    if "十" in s:
        head, _, tail = s.partition("十")
        tens = _CN_NUM.get(head, 1) if head else 1
        ones = _CN_NUM.get(tail, 0) if tail else 0
        if head and head not in _CN_NUM:
            return 0
        if tail and tail not in _CN_NUM:
            return 0
        return tens * 10 + ones
    return 0


def norm_text(text) -> str:
    """比对用的强归一：全角转半角、去所有空白与常见标点、小写。

    只用于签名/相似度比较，**绝不用于展示或落库**（会把正文改坏）。
    """
    s = str(text or "")
    out = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:      # 全角 ASCII → 半角
            ch = chr(code - 0xFEE0)
        elif code == 0x3000:              # 全角空格
            ch = " "
        out.append(ch)
    s = "".join(out).lower()
    return re.sub(r"[\s\u200b\ufeff。，、；：！？…—\-—~～“”‘’\"'（）()《》【】\[\]{}<>·.,;:!?/\\|*#]", "", s)


def lane_of(raw) -> str:
    """旧卡路线归一：认得就返回受控词，认不出返回空串。

    2026-11-25 去角色后新卡不再要求 lane；这里只服务于旧数据的展示与历史签名读取。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    for lane in LANES:
        if lane in s:
            return lane
    return ""


def relation_of(raw) -> str:
    """与底稿的关系归一：认「替换/强化/新增」及其近义；认不出返回空串（交给校验报错）。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    for rel in RELATIONS:
        if rel in s:
            return rel
    low = _norm_key(s)
    table = {
        "replace": "替换", "replacement": "替换", "change": "替换", "rewrite": "替换",
        "enhance": "强化", "strengthen": "强化", "improve": "强化", "reinforce": "强化",
        "add": "新增", "append": "新增", "insert": "新增", "extend": "新增",
    }
    if low in table:
        return table[low]
    if "替换" in s or "替代" in s or "换掉" in s:
        return "替换"
    if "强化" in s or "加强" in s or "放大" in s:
        return "强化"
    if "新增" in s or "增加" in s or "补充" in s:
        return "新增"
    return ""


def scope_of(raw) -> str:
    """作用面归一 → 「整体层」/「分卷N」（N 为阿拉伯数字）/ 其它原样小写串。

    「新增卷」「新卷」不合法：**工作台只改已有段落，不加卷**——加卷不会同步分卷表，
    新卷会在后续大纲环节静默丢失，且重新锁定会被判「换纲」清空章节。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    if "整体层" in s or "全书" in s or "整体" in s:
        return "整体层"
    if "新增卷" in s or "新卷" in s or "加卷" in s:
        return "新增卷"
    m = re.search(r"分卷\s*[：:]?\s*([0-9０-９一二三四五六七八九十百千]+)", s)
    if m:
        n = cn_to_int(m.group(1))
        if n > 0:
            return f"分卷{n}"
    m = re.search(r"[第]?\s*([0-9０-９一二三四五六七八九十百千]+)\s*卷", s)
    if m:
        n = cn_to_int(m.group(1))
        if n > 0:
            return f"分卷{n}"
    return s


def scope_index(scope: str) -> int:
    """「分卷3」→ 3；「整体层」→ 0；其它 → -1。"""
    m = re.match(r"^分卷\s*(\d+)$", str(scope or "").strip())
    return int(m.group(1)) if m else 0


def facets_of(raw) -> dict:
    """三词要素归一。

    接受 dict / "动词|对象|代价" / "动词,对象,代价" / 双语混写。
    任一缺失或不在词表 → 该项留空（`signature` 见缺项就把 sig_core 记空，
    只走字面查重——宁可少一层查重，也不要把错签名写进历史库）。
    """
    out = {"verb": "", "target": "", "cost": ""}
    if not raw:
        return out
    if isinstance(raw, dict):
        src = {}
        for k, v in raw.items():
            kk = _norm_key(k)
            if kk in ("verb", "动词", "动作", "action", "how"):
                src["verb"] = v
            elif kk in ("target", "对象", "作用对象", "object", "what", "受体"):
                src["target"] = v
            elif kk in ("cost", "代价", "价格", "price", "risk"):
                src["cost"] = v
    else:
        parts = [p for p in re.split(r"[|｜,，/、;；]+", str(raw)) if str(p).strip()]
        keys = ("verb", "target", "cost")
        src = {}
        for i, part in enumerate(parts[:3]):
            src[keys[i]] = part
        # 允许只给 1~2 个词并带中文标签，如「动词：交换」
        for part in parts:
            p = str(part)
            if "：" in p or ":" in p:
                label, _, value = re.split(r"[：:]", p, maxsplit=1)
                lk = _norm_key(label)
                if lk in ("verb", "动词", "动作"):
                    src["verb"] = value
                elif lk in ("target", "对象", "作用对象"):
                    src["target"] = value
                elif lk in ("cost", "代价"):
                    src["cost"] = value
    for key in ("verb", "target", "cost"):
        val = str(src.get(key) or "").strip()
        if not val:
            continue
        table = _FACET_ALIASES[key]
        val = table.get(val) or table.get(val.lower()) or ""
        if val in _FACET_TABLE[key]:
            out[key] = val
    return out


def facets_text(facets: dict) -> str:
    """三词给老板看的写法：「交换 · 记忆 · 遗忘」；缺项用「?」。"""
    if not isinstance(facets, dict) or not any(facets.values()):
        return ""
    return " · ".join((facets.get(k) or "?") for k in ("verb", "target", "cost"))


# =====================================================================
# 解析（不同模型的输出差异都在这里吃掉）
# =====================================================================

def _first_sentence(text: str, limit: int) -> str:
    """取第一句（句号/叹号/问号/分号/换行都算断句），超长补省略号。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return ""
    m = re.search(r"[^。！？；!?;]{1,%d}[。！？；!?;]?" % max(8, limit), s)
    out = (m.group(0) if m else s[:limit]).strip()
    if len(out) > limit:
        out = out[:limit - 1].rstrip() + "…"
    return out


def level_of(raw) -> str:
    """层级归一：认「素材/情节」，其余（含空）都算「总纲」。"""
    s = str(raw or "").strip()
    if not s:
        return "总纲"
    if "素材" in s or "细节" in s or "道具" in s:
        return "素材"
    if "情节" in s or "剧情" in s or "事件" in s:
        return "情节"
    return "总纲"


def _tags_of(raw) -> list[str]:
    """标签归一：list / 逗号分隔串都认，去 #、去重、最多 3 个、每个 ≤12 字。"""
    if isinstance(raw, str):
        parts = re.split(r"[,，、;；|/]+", raw)
    elif isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = []
    out: list[str] = []
    for p in parts:
        s = re.sub(r"\s+", " ", str(p)).strip().lstrip("#")
        if s and s not in out:
            out.append(s[:12])
        if len(out) >= 3:
            break
    return out


# =====================================================================
# 坑（2026-11-26：先找坑、再填坑）
# =====================================================================

def pit_of(raw) -> str:
    """坑号归一：「P1」「p 1」「坑1」「1」→「P1」；「0」「坑外」「—」→「0」；空/认不出 → ""。

    **空串 ≠ 0**：空串是「旧卡，没分坑」，0 是「明确自报的坑外点子」。界面把两者
    都归到「坑外 / 未分坑」，但验收时只有 0 才按坑外处理。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    if s in ("0", "０", "坑外", "坑外点子", "—", "-", "无", "none", "None", "null"):
        return "0"
    m = re.search(r"[Pp]\s*([0-9０-９]+)", s)
    if m:
        num = cn_to_int(m.group(1))
        return f"P{num}" if num > 0 else "0"
    m = re.search(r"(?:坑|坑号|第)\s*([0-9０-９]+)", s)
    if m:
        num = cn_to_int(m.group(1))
        return f"P{num}" if num > 0 else "0"
    if re.fullmatch(r"[0-9０-９]+", s):
        num = cn_to_int(s)
        return f"P{num}" if num > 0 else "0"
    return ""


def kind_of(raw) -> str:
    """填法类型归一：深挖 / 修补 / 加线。认不出 → 空串（旧卡与没自报的卡）。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    if "加线" in s or "新线" in s or "支线" in s or "加新" in s:
        return "加线"
    if "修补" in s or "修法" in s or "补逻辑" in s or "改逻辑" in s or "改正" in s:
        return "修补"
    if "深挖" in s or "挖深" in s or "展开" in s or "做实" in s:
        return "深挖"
    return ""


def pit_kind_of(raw) -> str:
    """坑类型归一：薄 / 理 / 平 / 用户指定。**认不出按薄处处理**（宁可多挖一处）。"""
    s = str(raw or "").strip()
    if not s:
        return "薄"
    if s in _PIT_KIND_ALIASES:
        return _PIT_KIND_ALIASES[s]
    for key, val in _PIT_KIND_ALIASES.items():
        if key and key in s:
            return val
    return "薄"


def dirs_of(raw) -> list[str]:
    """方向归一：「a/b/c」「a、b、c」、list 都认；去重、去「由你判断」占位、最多 6 个。"""
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = re.split(r"[\/｜|、,，;；]+", str(raw or ""))
    out: list[str] = []
    for p in parts:
        s = re.sub(r"\s+", " ", str(p)).strip()
        if not s or s in ("由你判断", "由你判断 ", "任意", "不限"):
            continue
        if s not in out:
            out.append(s[:24])
        if len(out) >= PIT_DIRS_MAX:
            break
    return out


def normalize_spot(raw, index: int = 1) -> dict:
    """把一个坑压成统一结构。dict / 半结构化都能吃，永不抛异常。

    `warn` 只放**程序核对出来**的问题（锚句对不上底稿、缺必填），界面打黄标用；
    被查出的坑**不删**——作者可以自己改锚句或直接删。
    """
    pit = {"id": "", "kind": "薄", "title": "", "anchor": "", "lack": "",
           "effect": "", "dirs": [], "scope": "", "checked": True, "warn": ""}
    if isinstance(raw, (list, tuple)):
        # 解析中间态：[类型, 坑名, 原句, 缺什么, 失去什么, 方向, 落点]
        vals = list(raw) + [""] * 8
        raw = {"kind": vals[0], "title": vals[1], "anchor": vals[2], "lack": vals[3],
               "effect": vals[4], "dirs": vals[5], "scope": vals[6]}
    if not isinstance(raw, dict):
        return pit
    pit["id"] = pit_of(raw.get("id") or raw.get("pit")) or f"P{max(1, int(index))}"
    pit["kind"] = pit_kind_of(raw.get("kind") or raw.get("type"))
    pit["title"] = re.sub(r"\s+", " ", str(raw.get("title") or raw.get("name") or "")).strip()
    pit["anchor"] = str(raw.get("anchor") or raw.get("quote") or "").strip()
    pit["lack"] = str(raw.get("lack") or raw.get("missing") or "").strip()
    pit["effect"] = str(raw.get("effect") or raw.get("lose") or "").strip()
    pit["dirs"] = dirs_of(raw.get("dirs") or raw.get("dir"))
    pit["scope"] = scope_of(raw.get("scope") or raw.get("land"))
    checked = raw.get("checked")
    pit["checked"] = True if checked is None else _as_bool(checked, True)
    if pit["title"]:
        pit["title"] = pit["title"][:20]
    elif pit["anchor"]:
        pit["title"] = re.sub(r"\s+", "", pit["anchor"])[:12]
    if not pit["title"]:
        pit["title"] = f"坑{index}"
    if len(pit["dirs"]) < PIT_DIRS_MIN:
        pit["dirs"] = pit["dirs"] + ["由你判断"]
    return pit


def normalize_spots(raw, *, max_pits: int | None = MAX_PITS,
                    max_checked: int | None = MAX_CHECKED_PITS) -> dict:
    """坑清单归一：{"core","keep","pits"}。旧批次没有 spots → 空清单（界面归「未分坑」）。

    永不抛异常：坏 JSON / 非 dict 一律当「没有坑」，绝不让整页崩。

    `max_pits` / `max_checked` 默认沿用一期的上限（8 个坑 / 勾 6 个）；群聊审议
    传 `None` = **不设上限**（2026-11-26 二期 A：坑数量不设上限，坑板只分组不拦）。
    """
    out = {"core": "", "keep": "", "pits": []}
    data = raw
    if isinstance(data, str):
        s = data.strip()
        data = None
        if s:
            try:
                data = json.loads(s)
            except (TypeError, ValueError):
                data = None
    if not isinstance(data, dict):
        return out
    out["core"] = re.sub(r"\s+", " ", str(data.get("core") or "")).strip()
    out["keep"] = re.sub(r"\s+", " ", str(data.get("keep") or "")).strip()
    pits = data.get("pits")
    if not isinstance(pits, list):
        return out
    seen: set[str] = set()
    checked_n = 0
    for i, item in enumerate(pits, 1):
        pit = normalize_spot(item, i)
        if pit["id"] in seen:            # 重号：顺移，别把两个坑合并
            n = 1
            while f"P{n}" in seen:
                n += 1
            pit["id"] = f"P{n}"
        seen.add(pit["id"])
        # 勾选上限在这里兜底（找坑一次给你 8 个坑时，超出的自动不勾）：
        # 界面上限只挡手动点，挡不住模型一次返回 8 个。群聊模式传 None = 不拦。
        if pit.get("checked"):
            checked_n += 1
            if max_checked is not None and checked_n > int(max_checked):
                pit["checked"] = False
        out["pits"].append(pit)
        if max_pits is not None and len(out["pits"]) >= int(max_pits):
            break
    return out


def spots_of_extra(extra, *, unlimited: bool = False) -> dict:
    """批次 `extra_json["spots"]` → 归一的坑清单（旧批次没有 → 空）。

    `unlimited=True`（群聊审议）不套 8 个坑 / 勾 6 个的一期上限：坑是模型边聊边补的，
    数量本来就该放开；恢复批次时按上限截断等于把老板看过的坑静默删掉。
    """
    if isinstance(extra, str):
        try:
            extra = json.loads(extra or "{}")
        except (TypeError, ValueError):
            extra = {}
    if not isinstance(extra, dict):
        return normalize_spots(None)
    if unlimited:
        return normalize_spots(extra.get("spots"), max_pits=None, max_checked=None)
    return normalize_spots(extra.get("spots"))


def checked_pits(spots, *, unlimited: bool = False) -> list[dict]:
    """勾选要挖的坑（去重、按 id 数字升序：勾选顺序不影响分配）。"""
    if unlimited:
        pits = normalize_spots(spots, max_pits=None, max_checked=None)["pits"]
    else:
        pits = normalize_spots(spots)["pits"]
    out = [p for p in pits if p.get("checked")]
    out.sort(key=lambda p: (cn_to_int(str(p.get("id") or "").lstrip("Pp")), p.get("id") or ""))
    return out


def pit_by_id(spots, pit_id: str) -> dict:
    target = pit_of(pit_id)
    for p in normalize_spots(spots)["pits"]:
        if p.get("id") == target:
            return p
    return {}


def pit_label(pit: dict) -> str:
    """一行标签：「P1 薄 · 受刑段只有四个字」——中栏组头与卡片徽标共用一份口径。"""
    pid = str(pit.get("id") or "")
    kind = str(pit.get("kind") or "")
    title = str(pit.get("title") or "")
    return " ".join(x for x in (pid, kind) if x) + (f" · {title}" if title else "")


def normalize_card(raw) -> dict:
    """把任意形状的原始卡片压成统一结构（旧 11 字段卡与新轻卡都认）。

    2026-11-25 起必填只有 title + body：
    - 缺 title / one_line → 用正文首句补；
    - 旧卡没有 body → 用 mechanism（再退 change / one_line）兜底；
    - tags / level 新字段，旧卡没有就空列表 / 「总纲」。
    整条没有任何内容才返回只带空字段的卡（由 `validate_card` 判 error）。
    """
    if not isinstance(raw, dict):
        return {}
    # 单层嵌套兜底：{"idea": {...}} / {"card": {...}}
    for wrapper in ("idea", "card", "item", "点子"):
        inner = raw.get(wrapper)
        if isinstance(inner, dict) and not any(
                _KEY_LOOKUP.get(_norm_key(k)) == "title" for k in raw):
            raw = inner
            break
    picked: dict[str, object] = {}
    for k, v in raw.items():
        std = _KEY_LOOKUP.get(_norm_key(k))
        if std and std not in picked:
            picked[std] = v
    card = {}
    for field in ("title", "body", "one_line", "why", "change", "mechanism",
                  "cost", "lane", "scope", "relation", "device"):
        val = picked.get(field)
        card[field] = "" if val is None else str(val).strip()
    card["lane"] = lane_of(card["lane"])
    card["scope"] = scope_of(card["scope"])
    card["relation"] = relation_of(card["relation"])
    card["facets"] = facets_of(picked.get("facets"))
    card["tags"] = _tags_of(picked.get("tags"))
    card["level"] = level_of(picked.get("level"))
    # 坑相关字段（2026-11-26）：单独扫一遍，**不覆盖**上面的 lane/scope 归一结果。
    # 空串 = 旧卡 / 没分坑；pit 明确写 0 才是「坑外点子」。
    pit_picked: dict[str, object] = {}
    for k, v in raw.items():
        std = _PIT_LOOKUP.get(_norm_key(k))
        if std and std not in pit_picked:
            pit_picked[std] = v
    card["pit"] = pit_of(pit_picked.get("pit"))
    card["dir"] = re.sub(r"\s+", " ", str(pit_picked.get("dir") or "")).strip()[:40]
    card["gain"] = str(pit_picked.get("gain") or "").strip()
    card["kind"] = kind_of(pit_picked.get("kind"))

    if not card["body"]:
        card["body"] = card["mechanism"] or card["change"] or card["one_line"]
    if not card["mechanism"]:
        card["mechanism"] = card["body"]
    if not card["title"]:
        card["title"] = _first_sentence(card["body"], 24).rstrip("。！？；!?;")
    if not card["one_line"]:
        card["one_line"] = _first_sentence(card["body"], 60)
    return card


def parse_cards(text: str) -> dict:
    """从模型输出里取点子卡数组。

    返回 {"cards": [...], "error": "", "warn": [...]}：
    - 先剥完成标志（`build_bare` 无条件注入「输出完成标志」协议，模型很可能在
      JSON 数组后面补一行【生成完毕】；`ai_task` 链路已剥过一次，这里幂等兜底）；
    - 再走 `jsonx.extract_json_list_best`（围栏/前后缀说明/截断抢救/裸词补引号全在里面；
      **残稿散卡与重写完整稿并存时取完整那份**，不取第一处命中——2026-11-29 线上事故）；
    - 解析失败才试一次全角引号抢救（**只换引号，不换全角冒号**——换冒号会伤正文）；
    - 顶层是 {"cards": [...]} 这类包装时展开。
    """
    warn: list[str] = []
    raw = text or ""
    try:
        from .endmark import strip_end_mark
        cleaned, _hit = strip_end_mark(raw)
        if cleaned.strip():
            raw = cleaned
    except Exception:
        pass
    if not raw.strip():
        return {"cards": [], "error": "输出为空", "warn": warn}

    try:
        from . import jsonx
    except Exception:
        return {"cards": [], "error": "JSON 解析模块不可用", "warn": warn}

    items, err = jsonx.extract_json_list_best(raw)
    if items is None:
        mined = raw.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
        items, err2 = jsonx.extract_json_list_best(mined)
        if items is not None:
            warn.append("全角引号已自动修正")
            err = None
        else:
            err = err2 or err

    if items is None:
        return {"cards": [], "error": str(err or "不是合法 JSON"), "warn": warn}

    # 顶层包装：单个对象里挂着 cards/ideas/items 数组
    if len(items) == 1 and isinstance(items[0], dict):
        for key in ("cards", "ideas", "items", "data", "result", "点子", "候选"):
            inner = items[0].get(key)
            if isinstance(inner, list) and inner:
                items = inner
                break

    cards: list[dict] = []
    for it in items:
        card = normalize_card(it)
        if card:
            cards.append(card)
        else:
            warn.append("丢弃了 1 个非对象条目")
    if not cards:
        return {"cards": [], "error": "解析出的条目里没有可用点子卡", "warn": warn}
    return {"cards": cards, "error": "", "warn": warn}


def parse_spots(text: str, *, base: str = "", limit: int | None = MAX_PITS) -> dict:
    """解析找坑模型的逐行输出。**永不抛异常**；一行都认不出才 error。

    协议（全/半角分隔符与 Markdown 装饰都认）：
      @ 核心：一句话
      K 不能动：主线结局；人物底线；时代背景
      P1 薄｜坑名｜底稿原句｜现在缺什么｜读者会失去什么｜方向1/方向2｜落点

    - 类型只认薄/理/平/用户指定，认不出按薄处（宁可多挖一处）；
    - 锚句逐字核对：`norm_text` 后不是底稿子串 → 该坑打 `warn`（**不删**，作者可改）；
    - 超过 `limit` 只保留前 limit 个并记 warn（按模型给的「不改就最可惜」排序）。
    """
    out = {"core": "", "keep": "", "pits": [], "error": "", "warn": [],
           "raw": text or ""}
    base_norm = norm_text(base)
    lines = [ln.strip() for ln in (text or "").splitlines()]
    for raw_line in lines:
        line = raw_line.lstrip("-*·> ").strip()
        if not line:
            continue
        # 去掉 Markdown 粗体/行内代码装饰，但不碰正文里的星号
        line = re.sub(r"^(\*\*|__)(.*)\1$", r"\2", line).strip()
        flat = line.replace("｜", "|")
        # --- 核心 ---
        m = re.match(r"^[@＠]\s*(?:核心\s*[：:|｜]\s*)?(.*)$", flat)
        if m and not out["core"]:
            out["core"] = m.group(1).strip()
            continue
        m = re.match(r"^核心\s*[：:|｜]\s*(.*)$", flat)
        if m and not out["core"]:
            out["core"] = m.group(1).strip()
            continue
        # --- 不能动 ---
        m = re.match(r"^[Kk]\s*(?:不能动\s*[：:|｜]\s*)?(.*)$", flat)
        if m and not out["keep"]:
            out["keep"] = m.group(1).strip()
            continue
        m = re.match(r"^不能动\s*[：:|｜]\s*(.*)$", flat)
        if m and not out["keep"]:
            out["keep"] = m.group(1).strip()
            continue
        # --- 坑 ---
        m = re.match(r"^[Pp]\s*([0-9０-９]+)\s*[.、:：]?\s*(.*)$", flat)
        if not m:
            continue
        if limit is not None and int(limit) > 0 and len(out["pits"]) >= int(limit):
            out["warn"].append(f"坑超过 {limit} 个，只保留前 {limit} 个")
            break
        num = cn_to_int(m.group(1)) or (len(out["pits"]) + 1)
        rest = m.group(2)
        parts = [p.strip() for p in rest.split("|")]
        # 第一段可能只剩类型（「薄」「薄处」），也可能直接是坑名
        kind = pit_kind_of(parts[0]) if parts else "薄"
        if parts and _looks_like_pit_kind(parts[0]):
            parts = parts[1:]
        pit = normalize_spot({
            "id": f"P{num}",
            "kind": kind,
            "title": parts[0] if len(parts) > 0 else "",
            "anchor": parts[1] if len(parts) > 1 else "",
            "lack": parts[2] if len(parts) > 2 else "",
            "effect": parts[3] if len(parts) > 3 else "",
            "dirs": parts[4] if len(parts) > 4 else "",
            "scope": parts[5] if len(parts) > 5 else "",
        }, num)
        warn = ""
        if not pit.get("anchor"):
            warn = "没写底稿原句（必须逐字抄一句底稿）"
        elif base_norm and norm_text(pit["anchor"]) not in base_norm:
            warn = "锚句对不上底稿"
        elif not pit.get("effect"):
            warn = "没写「读者会失去什么」"
        pit["warn"] = warn
        if warn:
            out["warn"].append(f"{pit['id']} {warn}")
        out["pits"].append(pit)
    if not (out["pits"] or out["core"] or out["keep"]):
        out["error"] = "找坑输出无法解析（没有认出任何一行）"
    if out["pits"] and len(out["pits"]) < 3:
        out["warn"].append("只找到不到 3 个坑：总纲可能已经够细，也可以直接去分卷")
    return out


def _looks_like_pit_kind(text: str) -> bool:
    """这一段是不是「只有类型词」（薄/薄处/理/不合理/平/平庸/用户指定）。"""
    s = re.sub(r"[\s\[\]（）()【】]", "", str(text or ""))
    if not s or len(s) > 6:
        return False
    return s in _PIT_KIND_ALIASES


def goal_pits(goal: str, *, start: int = 1) -> list[dict]:
    """把「想挖什么」的每一行转成「用户指定」的坑（一行一个）。

    这两处是同一个东西：老板手写的每一行既进找坑任务（别重复提），也直接进填坑
    任务（照这个挖）。返回的坑 `checked=True`——是他自己写的，当然要挖。
    """
    out: list[dict] = []
    for ln in str(goal or "").splitlines():
        s = re.sub(r"^\s*[-*·\d.、)）]+\s*", "", ln).strip()
        if not s:
            continue
        out.append(normalize_spot({
            "id": f"P{start + len(out)}",
            "kind": "用户指定",
            "title": s[:20],
            "anchor": "",
            "lack": s,
            "effect": "",
            "dirs": ["由你判断"],
            "scope": "由你判断",
        }, start + len(out)))
    return out


def merge_spots(*groups) -> dict:
    """合并多份坑清单（找坑结果 + 用户指定 + 手写）：按 id 去重，后者不覆盖前者。"""
    out = {"core": "", "keep": "", "pits": []}
    seen: set[str] = set()
    for g in groups:
        if not g:
            continue
        data = normalize_spots(g) if not isinstance(g, dict) or "pits" not in g else g
        if not out["core"] and data.get("core"):
            out["core"] = str(data.get("core") or "")
        if not out["keep"] and data.get("keep"):
            out["keep"] = str(data.get("keep") or "")
        for pit in data.get("pits") or []:
            pid = str(pit.get("id") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            out["pits"].append(dict(pit))
    out["pits"].sort(key=lambda p: (cn_to_int(str(p.get("id") or "").lstrip("Pp")),
                                    str(p.get("id") or "")))
    return out


def normalize_workbench(raw) -> dict:
    """工作台设置归一：坏 JSON / 越界值一律回落默认，永不抛异常。

    只保留群聊仍在读的两项；旧版流水线的字段（模式/汇总官/每坑填法/报账）
    在 2026-11-27 随流水线一起删除，读进来直接忽略。
    """
    cfg = dict(DEFAULT_WORKBENCH)
    data = raw
    if isinstance(data, str):
        s = data.strip()
        data = None
        if s:
            try:
                data = json.loads(s)
            except (TypeError, ValueError):
                data = None
    if not isinstance(data, dict):
        return cfg
    cfg["rewrite_profile_id"] = max(0, _safe_int(data.get("rewrite_profile_id"),
                                                cfg["rewrite_profile_id"]))
    cfg["reuse_warn"] = max(1, _safe_int(data.get("reuse_warn"), cfg["reuse_warn"]))
    return cfg


def _as_bool(value, default: bool) -> bool:
    """宽松布尔：兼容 "0"/"false"/"no"/"off" 这类存档写法。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() not in ("0", "false", "no", "off", "")


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip().split(".")[0])
    except (TypeError, ValueError, AttributeError):
        return default


def split_forbidden(forbid) -> list[str]:
    """禁用套路表（一行一个）→ 列表。空/空白项忽略。"""
    if isinstance(forbid, (list, tuple)):
        lines = [str(x) for x in forbid]
    else:
        lines = str(forbid or "").splitlines()
    return [ln.strip() for ln in lines if ln and ln.strip()]


# =====================================================================
# 校验
# =====================================================================

def _card_full_text(card: dict) -> str:
    tags = " ".join(str(t) for t in (card.get("tags") or []))
    return " ".join(str(card.get(k) or "") for k in
                    ("title", "body", "one_line", "why", "change", "mechanism",
                     "cost", "device")) + " " + tags


def validate_card(card: dict, *, base_indexes=None, forbidden=()) -> list[dict]:
    """单卡校验。**只有「整条没内容 / 命中禁用套路」是 error**（不可勾选），
    其余一律 warn：2026-11-25 起头脑风暴不再被表格卡住。

    base_indexes：底稿里存在的卷号集合。落点写错只提醒，吸收时按「落点由你判断」处理。
    """
    issues: list[dict] = []

    def add(code, level, note):
        issues.append({"code": code, "level": level, "note": note})

    if not card:
        add("schema_missing", "error", "不是有效卡片")
        return issues

    if not str(card.get("body") or "").strip():
        add("schema_missing", "error", "整条没有内容")

    over = []
    for field, limit in FIELD_LIMITS.items():
        val = str(card.get(field) or "")
        if len(val) > limit:
            over.append(f"{field} {len(val)}/{limit}")
    if over:
        add("too_long", "warn", "超出长度上限（不影响使用）：" + "、".join(over))

    body = str(card.get("body") or "")
    if body and len(body) < 40:
        add("too_short", "warn", "内容少于 40 字，可能太笼统")

    scope = str(card.get("scope") or "")
    if scope:
        if scope == "新增卷":
            add("scope_hint", "warn", "工作台不支持新增卷（加卷请到分卷页），吸收时按「落点由你判断」")
        elif scope != "整体层":
            idx = scope_index(scope)
            if idx <= 0:
                add("scope_hint", "warn",
                    f"落点「{scope}」不是「整体层」或「分卷N」，吸收时按「落点由你判断」")
            elif base_indexes is not None and idx not in base_indexes:
                add("scope_hint", "warn", f"底稿里没有{scope}，吸收时按「落点由你判断」")

    text = _card_full_text(card)
    hit = [t for t in split_forbidden(forbidden) if t and t in text]
    if hit:
        add("forbidden_trope", "error", "命中禁用套路：" + "、".join(hit[:3]))

    # 章节级细节（先把「第N卷」抹掉再判，避免把合法的结构层表述误伤）
    probe = _VOLUME_REF_RE.sub("", text)
    if _CHAPTER_DETAIL_RE.search(probe):
        add("chapter_detail", "warn", "写到章节/对白/分镜这一层了，吸收时会按玩法处理")

    # 疑似新人物 / 新线（2026-11-26）：本地关键词只提醒、不作废——真正的判据是
    # 汇总官的三问与作者自己看。这条存在的意义是让老板在勾选前就看见风险。
    hit_words = [w for w in ADDLINE_KEYWORDS if w in text]
    if hit_words:
        add("addline_hint", "warn",
            "疑似新人物或新线（" + "、".join(hit_words[:3])
            + "），请核对是否只动已有场景")

    vague = sum(text.count(w) for w in _VAGUE_WORDS)
    if vague >= 3:
        add("vague", "warn", f"「更加/更深刻」这类空话出现 {vague} 次，说服力弱")
    return issues


def device_consensus(cards: list[dict]) -> str:
    """全批中央装置多数票。全批都空 → 空串（不检查，避免全空时互相误报）。"""
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    for c in cards or []:
        dev = str(c.get("device") or "").strip()
        if not dev:
            continue
        key = norm_text(dev)
        counts[key] = counts.get(key, 0) + 1
        names.setdefault(key, dev)
    if not counts:
        return ""
    best = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    return names.get(best[0], "")


def validate_batch(cards: list[dict], *, base_indexes=None, forbidden=()) -> tuple[list[dict], dict]:
    """整批校验：给每张卡挂 issues/sig/selectable，返回 (cards, stats)。

    装置多数票仍算出来（吸收反馈要用），但不再参与单卡校验。
    """
    cards = list(cards or [])
    consensus = device_consensus(cards)
    stats = {"total": len(cards), "ok": 0, "error": 0, "warn": 0, "merged": 0, "clusters": 0}
    for card in cards:
        issues = validate_card(card, base_indexes=base_indexes, forbidden=forbidden)
        card["issues"] = issues
        has_error = any(i["level"] == "error" for i in issues)
        card["selectable"] = 0 if has_error else 1
        core, exact, shown = signature(card)
        card["sig_core"], card["sig_exact"], card["sig_text"] = core, exact, shown
        if has_error:
            stats["error"] += 1
        else:
            stats["ok"] += 1
        if any(i["level"] == "warn" for i in issues):
            stats["warn"] += 1
    stats["device"] = consensus
    return cards, stats


def signature(card: dict) -> tuple[str, str, str]:
    """算 (sig_core, sig_exact, sig_text)。

    - sig_exact：正文（body，旧卡退 mechanism）强归一后的 sha1 → 抓「同批换皮」。
    - sig_core：`路线|动词|对象|代价` 的 sha1，**不含装置名** → 跨书可比。
      三词任一缺失 → 空串（新轻卡大多没有 facets，改走文字查重 + 汇总官语义去重）。
    - sig_text：给人看的签名原文（正文前 120 字，界面证据抽屉用）。
    """
    body = str(card.get("body") or card.get("mechanism") or "")
    exact = hashlib.sha1(norm_text(body).encode("utf-8")).hexdigest() if norm_text(body) else ""
    facets = card.get("facets") or {}
    core = ""
    if all(str(facets.get(k) or "") for k in ("verb", "target", "cost")):
        raw = "|".join([str(card.get("lane") or ""), str(facets.get("verb") or ""),
                        str(facets.get("target") or ""), str(facets.get("cost") or "")])
        core = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    return core, exact, body.strip()[:120]


def refresh_signature(card: dict) -> dict:
    """卡片任何字段改过之后必须重算签名（修复回来的卡尤其如此）。"""
    core, exact, shown = signature(card)
    card["sig_core"], card["sig_exact"], card["sig_text"] = core, exact, shown
    return card


def _absorb_into(head: dict, card: dict) -> None:
    """把 card 并进 head：来源合并、正文取更长、error 不洗白、签名重算。"""
    who = card.get("officer_name") or card.get("officer") or ""
    if who and who not in head.setdefault("merged_from", []):
        head["merged_from"].append(who)
    head["merged_count"] = int(head.get("merged_count") or 1) + int(card.get("merged_count") or 1)
    if len(str(card.get("body") or "")) > len(str(head.get("body") or "")):
        for field in ("body", "title", "one_line", "why", "change", "mechanism",
                      "cost", "tags"):
            if card.get(field):
                head[field] = card[field]
    if not card.get("selectable", 1):
        head["selectable"] = 0
    head["issues"] = _merge_issues(head.get("issues"), card.get("issues"))
    refresh_signature(head)


def _merge_issues(a, b) -> list[dict]:
    out: list[dict] = []
    seen = set()
    for item in list(a or []) + list(b or []):
        if not isinstance(item, dict):
            continue
        key = (item.get("code"), item.get("note"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def cluster_by_core(cards: list[dict]) -> list[dict]:
    """按机制族签名聚类（同族不同文：8 张卡其实只有 4 个方向）。

    返回按首现顺序的组列表：[{"sig_core":..,"label":..,"cards":[...]}]。
    `sig_core` 为空或组内只有 1 条 → 也各成一组（界面按 len 决定折不折）。
    """
    order: list[str] = []
    groups: dict[str, list[dict]] = {}
    for card in cards or []:
        core = str(card.get("sig_core") or "")
        key = core or f"_solo_{id(card)}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(card)
    out = []
    for key in order:
        members = groups[key]
        label = ""
        if key.startswith("_solo_"):
            label = ""
        else:
            first = members[0]
            label = facets_text(first.get("facets") or {})
        out.append({"sig_core": "" if key.startswith("_solo_") else key,
                    "label": label, "cards": members,
                    "lane": (members[0].get("lane") or "") if members else ""})
    return out


def cluster_by_tags(cards: list[dict]) -> list[dict]:
    """兜底分组：按标签归族；没标签的按标题 + 一句话相似度（≥0.7）并入。

    汇总官没跑/失败时用它，保证界面仍按组展示。返回结构与 `cluster_by_core` 一致。
    """
    groups: list[dict] = []
    by_tag: dict[str, dict] = {}
    for card in cards or []:
        tags = [str(t) for t in (card.get("tags") or []) if str(t).strip()]
        target = None
        for t in tags:
            target = by_tag.get(norm_text(t))
            if target is not None:
                break
        if target is None:
            mine = norm_text(f"{card.get('title') or ''}{card.get('one_line') or ''}")
            for g in groups:
                head = g["cards"][0]
                other = norm_text(f"{head.get('title') or ''}{head.get('one_line') or ''}")
                if not mine or not other:
                    continue
                if mine in other or other in mine:
                    target = g
                    break
                sm = difflib.SequenceMatcher(None, mine, other)
                if sm.quick_ratio() >= 0.7 and sm.ratio() >= 0.7:
                    target = g
                    break
        if target is None:
            target = {"sig_core": "", "label": "", "cards": []}
            groups.append(target)
        target["cards"].append(card)
        for t in tags:
            by_tag.setdefault(norm_text(t), target)
        if tags and not target["label"]:
            target["label"] = "#" + tags[0]
    return groups


# =====================================================================
# 历史库：查重（带性能护栏）与事前避重
# =====================================================================

def _json_list(raw) -> list:
    try:
        val = json.loads(raw or "[]")
        return val if isinstance(val, list) else []
    except (TypeError, ValueError):
        return []


def history_hits(cards: list[dict], gstore, project_uuid: str = "",
                 *, limit: int = 500, ratio: float = 0.70,
                 prefilter: float = 0.6, top: int = 3) -> dict:
    """跨书历史命中。返回 {卡下标: 证据 dict}，证据由页面固化进 idea_items.history_json。

    两层判据：
    1. **同机制族**（sig_core 相同）：`use_count` 按**该族所有卡累加**（同族多卡要
       求和，不是取一条），并给出最近一次用的书名。
    2. **文字相似**：取最近 `limit` 条，先 `quick_ratio()`（线性，便宜）预筛
       ≥`prefilter`，再算精确 `ratio()` ≥`ratio`。**先粗筛再精算是硬要求**：
       500 条 × 12 张卡全量 ratio() 是平方级，会把界面卡住好几秒。
       2026-11-25 去掉「同路线才比」限制：新轻卡多数没有 lane，同路线过滤等于不查重。

    措辞红线：只产出「签名相同 / 文字相似 X% / 用过 N 次」这种相对陈述。
    """
    rows = []
    try:
        rows = gstore.idea_cards_list(kind="idea", limit=limit, dedup_only=True)
    except Exception:
        rows = []
    prepared = []
    for r in rows:
        try:
            card_json = json.loads(r.get("card_json") or "{}")
        except (TypeError, ValueError):
            card_json = {}
        body = str(card_json.get("body") or card_json.get("mechanism") or r.get("sig_text") or "")
        prepared.append((r, norm_text(body)))

    out: dict[int, dict] = {}
    for idx, card in enumerate(cards or []):
        core = str(card.get("sig_core") or "")
        core_rows = [r for r in rows if core and r.get("sig_core") == core]
        core_use = sum(int(r.get("use_count") or 0) for r in core_rows)
        last = None
        if core_rows:
            newest = max(core_rows, key=lambda r: (str(r.get("last_used_at") or ""), int(r.get("id") or 0)))
            log = _json_list(newest.get("use_log"))
            last = {
                "card_id": int(newest.get("id") or 0),
                "title": newest.get("title") or "",
                "project": (log[-1] or {}).get("title") if log else (newest.get("source_project_title") or ""),
                "at": newest.get("last_used_at") or "",
            }
        mine = norm_text(card.get("body") or card.get("mechanism") or "")
        hits: list[dict] = []
        if mine:
            for row, other in prepared:
                if not other:
                    continue
                sm = difflib.SequenceMatcher(None, mine, other)
                if sm.quick_ratio() < prefilter:
                    continue          # 线性预筛：500 条 × 12 张卡全量 ratio() 会卡住界面
                score = sm.ratio()
                if score < ratio:
                    continue
                hits.append({
                    "card_id": int(row.get("id") or 0),
                    "title": row.get("title") or "",
                    "one_line": row.get("one_line") or "",
                    "ratio": round(score, 3),
                    "use_count": int(row.get("use_count") or 0),
                    "same_project": bool(project_uuid and row.get("source_project_uuid") == project_uuid),
                    "project": row.get("source_project_title") or "",
                })
        hits.sort(key=lambda h: (-h["ratio"], -h["use_count"]))
        hits = hits[:top]
        same_project = any(h["same_project"] for h in hits) or any(
            r.get("source_project_uuid") == project_uuid and project_uuid and r.get("sig_core") == core
            for r in core_rows)
        if not core_use and not hits:
            continue
        out[idx] = {
            "core_use": core_use,
            "core_last": last,
            "text_hits": hits,
            "same_project": bool(same_project),
        }
    return out


def avoid_lines(gstore, limit: int = 20) -> list[str]:
    """事前避重素材：用过次数最多 + 最近用过的历史点子，塞进每位官的禁令段。

    为什么事前塞而不是事后报警：事后查重是「先花钱造一堆用过的点子，再告诉你用过」，
    同样一次调用，事前约束产出的东西明显更新。
    """
    try:
        rows = gstore.idea_cards_list(kind="idea", limit=800, dedup_only=True)
    except Exception:
        return []
    rows = [r for r in rows if int(r.get("use_count") or 0) > 0]
    # 两次稳定排序：先时间新→旧，再次数多→少（次数是主序，同次数时新的在前）
    rows.sort(key=lambda r: str(r.get("last_used_at") or ""), reverse=True)
    rows.sort(key=lambda r: -int(r.get("use_count") or 0))
    rows = rows[:max(1, int(limit))]
    lines = []
    for r in rows:
        desc = str(r.get("one_line") or r.get("title") or r.get("sig_text") or "")
        desc = re.sub(r"\s+", " ", desc).strip()[:60]
        book = str(r.get("source_project_title") or "").strip()
        prefix = f"《{book}》" if book else "（旧项目）"
        lines.append(f"· {prefix}用过 {int(r.get('use_count') or 0)} 次：{desc}")
    return lines


def project_avoid_lines(gstore, project_uuid: str, *, exclude_batch_id: int = 0,
                        limit: int = 80) -> list[str]:
    """本书以前批次提过的点子（跨批避重）：换一批时不再重提。

    只列标题——本批提案要的是「这个方向提过了」，不需要全文。
    """
    if not project_uuid:
        return []
    try:
        rows = gstore.idea_items_by_project(project_uuid,
                                            exclude_batch_id=exclude_batch_id,
                                            limit=max(1, int(limit)))
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for r in rows or []:
        title = str(r.get("title") or "").strip()
        if not title:
            try:
                card = json.loads(r.get("card_json") or "{}")
            except (TypeError, ValueError):
                card = {}
            title = str(card.get("title") or "").strip()
        key = norm_text(title)
        if not title or key in seen:
            continue
        seen.add(key)
        out.append("· " + title[:40])
    return out


def liked_lines(gstore, project_uuid: str = "", n: int = 4) -> list[str]:
    """作者口味参照：最近吸收过的几条点子（先本书，再别的书）。

    只当「具体程度与胆量」的样例；模板里明确写了内容不许沿用。
    """
    try:
        rows = gstore.idea_cards_list(kind="idea", limit=300, dedup_only=True)
    except Exception:
        return []
    rows = [r for r in rows if int(r.get("use_count") or 0) > 0]
    rows.sort(key=lambda r: str(r.get("last_used_at") or ""), reverse=True)

    def line(row):
        try:
            card = json.loads(row.get("card_json") or "{}")
        except (TypeError, ValueError):
            card = {}
        desc = str(card.get("one_line") or card.get("title")
                   or row.get("one_line") or row.get("title") or "")
        desc = re.sub(r"\s+", " ", desc).strip()[:80]
        book = str(row.get("source_project_title") or "").strip()
        if not desc:
            return ""
        return f"· 《{book}》吸收过：{desc}" if book else f"· 吸收过：{desc}"

    same = [r for r in rows if project_uuid and r.get("source_project_uuid") == project_uuid]
    other = [r for r in rows if not (project_uuid and r.get("source_project_uuid") == project_uuid)]
    picked = (same + other)[:max(0, int(n))]
    return [ln for ln in (line(r) for r in picked) if ln]


# =====================================================================
# 上下文适配（逐官不同模型的核心）
# =====================================================================

def estimate_tokens(text: str, ratio: float = DEFAULT_TOKEN_RATIO) -> int:
    """与 `api.estimate_tokens` 同口径（字符 × 系数）。不 import api，避免拖 requests。"""
    if not text:
        return 0
    return max(1, int(len(text) * ratio))


def context_budget(profile: dict, reserve_ratio: float = DEFAULT_RESERVE_RATIO) -> int:
    """可用上下文 token。**与 `Assembler.context_budget` 逐字同口径**（测试会断言）。

    `context_length` 默认 1000000 多半是「没填」，不能信——所以 auto 模式还要叠
    一条硬顶（见 `fit_base`），不然会把 20 万字底稿整个贴给一个实际只有 8k 上下文的渠道。
    """
    ctx = int((profile or {}).get("context_length") or DEFAULT_CONTEXT_LENGTH)
    return max(4000, int(ctx * float(reserve_ratio)))


def _overview_head(overview: str) -> str:
    """overview 里若还挂着分卷小节（## 整体层 后面直接跟 ### 分卷N），只留前面的整体层。

    解析器把「整体层」H2 段一直取到文末，所以 `overview` 常包含全部卷；再逐卷摘要
    就会把每卷正文贴两遍（费钱、也把摘要撑满）。
    """
    text = (overview or "").strip()
    m = re.search(r"(?m)^\s*(?:#{2,3}\s*|■\s*)分卷", text)
    return text[:m.start()].strip() if m else text


def digest_base(base: str, per_volume: int = 600) -> str:
    """底稿摘要：整体层全文 + 每卷「卷名 + 前 N 字」。

    提案只需要结构，不需要逐字底稿；摘要投喂省钱且明显降低「装不下」的概率。
    """
    text = (base or "").strip()
    if not text:
        return ""
    try:
        from .pipeline import Pipeline
        parsed = Pipeline.parse_synopsis_volumes(text)
    except Exception:
        return text[:per_volume * 3]
    overview = _overview_head(parsed.get("overview") or "")
    volumes = parsed.get("volumes") or []
    if not volumes:
        return text[:per_volume * 3]
    parts = []
    if overview:
        parts.append("## 整体层\n" + overview)
    for v in volumes:
        body = (v.get("content") or "").strip()
        head = body[:per_volume]
        tail = "…" if len(body) > per_volume else ""
        parts.append(f"## 分卷{v.get('index')}：{v.get('title') or ''}\n{head}{tail}")
    return "\n\n".join(parts)


def fit_base(base: str, profile: dict, *, overhead_tokens: int = 1500,
             mode: str = "auto", reserve_ratio: float = DEFAULT_RESERVE_RATIO,
             token_ratio: float = DEFAULT_TOKEN_RATIO, out_reserve: int = 2000,
             hard_cap: int = 24000) -> dict:
    """按该官自己的档案决定投喂全文/摘要/禁用。

    为什么必须逐官算：`build_bare` 的模块（破甲/任务指令/完成标志）全是 critical，
    `_finalize` 一个都不裁 → 底稿大了不是被裁剪，是**请求直接失败**。所以「装不下」
    必须在开跑前判掉，而不是等渠道返回 400。

    返回 {"mode":"full"/"digest"/"disabled", "text":..., "chars":n, "reason":...}。
    """
    text = (base or "").strip()
    if not text:
        return {"mode": "disabled", "text": "", "chars": 0, "reason": "底稿为空"}
    budget = context_budget(profile, reserve_ratio)
    avail_tok = budget - int(overhead_tokens) - int(out_reserve)
    avail_chars = int(avail_tok / max(0.1, float(token_ratio))) if avail_tok > 0 else 0
    mode = str(mode or "auto").lower()
    if mode not in ("auto", "full", "digest"):
        mode = "auto"

    if mode == "full":
        if estimate_tokens(text, token_ratio) > budget * 0.8:
            return {"mode": "disabled", "text": "", "chars": 0,
                    "reason": f"上下文 {budget} token 装不下全文（{len(text)} 字），"
                              f"请改「自动」或换大上下文模型"}
        return {"mode": "full", "text": text, "chars": len(text), "reason": ""}

    if mode == "digest":
        digest = digest_base(text)
        if avail_chars <= 0 or estimate_tokens(digest, token_ratio) > max(1000, avail_tok):
            return {"mode": "disabled", "text": "", "chars": 0,
                    "reason": f"上下文太小（{budget} token），装不下底稿摘要"}
        return {"mode": "digest", "text": digest, "chars": len(digest), "reason": ""}

    # auto：够就全文，不够就摘要；摘要也装不下才禁用
    if len(text) <= min(int(hard_cap), avail_chars) and avail_chars > 0:
        return {"mode": "full", "text": text, "chars": len(text), "reason": ""}
    digest = digest_base(text)
    if avail_chars <= 0 or estimate_tokens(digest, token_ratio) > max(1000, avail_tok):
        return {"mode": "disabled", "text": "", "chars": 0,
                "reason": f"上下文太小（{budget} token），装不下底稿摘要"}
    return {"mode": "digest", "text": digest, "chars": len(digest), "reason": ""}


def focus_base(base: str, volume_no: int) -> str:
    """聚焦某一卷时的底稿：整体层全文 + 该卷全文 + 其余卷各留一行。

    为什么不全塞：其余卷只需要卷名做衔接参照，全文白烧 token、还分散注意力。
    """
    text = (base or "").strip()
    n = int(volume_no or 0)
    if not text or n <= 0:
        return text
    pb = parse_base(text)
    volumes = pb.get("volumes") or []
    if not volumes:
        return text
    parts = []
    overview = _overview_head(pb.get("overview") or "")
    if overview:
        parts.append("## 整体层\n" + overview)
    for v in volumes:
        idx = int(v.get("index") or 0)
        title = str(v.get("title") or "")
        body = str(v.get("content") or "").strip()
        if idx == n:
            parts.append(f"### 分卷{idx}：{title}\n{body}")
        else:
            parts.append(f"### 分卷{idx}：{title}\n（本次不聚焦，保持原样；只列卷名供衔接参考）")
    return "\n\n".join(parts)


# =====================================================================
# 成本预估（逐官明细 + 分币种，不同档案币种绝不混算）
# =====================================================================

def fmt_cost(by_currency: dict) -> str:
    """「约 ¥0.42 ｜ $0.03」；全 0 时给「约 0」。"""
    if not by_currency:
        return "约 0"
    parts = []
    for cur, val in by_currency.items():
        symbol = "¥" if cur in ("元", "CNY", "RMB", "¥") else ("$" if cur in ("$", "USD", "美元") else "")
        parts.append(f"{symbol}{val:.2f}" if symbol else f"{val:.2f} {cur}")
    return "约 " + " ｜ ".join(parts)


# =====================================================================
# 提示词渲染
# =====================================================================


def _valid_idx(idx: int, count: int) -> bool:
    return idx >= 0 and (count <= 0 or idx < count)


def _digest_idx_list(raw) -> list[int]:
    """「3」「2,4」「3-5」「2、4 至 6」→ 0-based 下标列表（空/认不出 → []）。"""
    s = re.sub(r"\s*([-~至])\s*", r"\1", str(raw or ""))
    out: list[int] = []
    for part in re.split(r"[、,，\s]+", s):
        m = re.match(r"^#?(\d+)(?:[-~](\d+))?$", part.strip())
        if not m:
            continue
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        for k in range(a, b + 1):
            out.append(k - 1)
    return out


def _card_identity(card: dict) -> str:
    """合并挂靠用的稳定身份：优先条目 id（重建/合并后仍指向同一张卡）。"""
    iid = card.get("_item_id")
    if iid:
        return f"iid:{int(iid)}"
    sig = str(card.get("sig_exact") or "").strip()
    return "sig:" + sig if sig else f"k:{card.get('title') or ''}|{card.get('scope') or ''}"


# 公开别名：界面挂靠「被合并卡 → 目标卡」时用（不进数据库）
card_identity = _card_identity


def apply_digest(cards: list[dict], digest: dict) -> dict:
    """把汇总结果贴到卡上（**不删任何一张卡**）。

    - `_group` / `_group_summary`：界面按组展示；
    - `_pick_reason`：建议先看（置顶 + 理由）；
    - `_merged_into`：被合并的卡仍保留，挂在目标卡下；勾选态转移到目标；
    - `_addline` / `_addline_reason`：疑似加线（2026-11-26）——**不进建议先看**，
      默认不勾；作者仍可手动勾。
    - 没归组的卡不硬塞，界面按「未归组」展示。
    """
    cards = list(cards or [])
    digest = digest or {}
    for c in cards:
        for key in ("_group", "_group_summary", "_pick_reason", "_merged_into",
                    "_merge_target", "_merge_reason", "_addline", "_addline_reason"):
            c.pop(key, None)
    for g in digest.get("groups") or []:
        for idx in g.get("members") or []:
            if 0 <= idx < len(cards):
                cards[idx]["_group"] = g.get("name") or ""
                cards[idx]["_group_summary"] = g.get("summary") or ""
    picks = 0
    for p in digest.get("picks") or []:
        idx = int(p.get("idx") if isinstance(p, dict) else -1)
        if 0 <= idx < len(cards):
            cards[idx]["_pick_reason"] = str(p.get("reason") or "")
            picks += 1
    flagged = 0
    for f in digest.get("flagged") or []:
        idx = _safe_int(f.get("idx") if isinstance(f, dict) else -1, -1)
        if not (0 <= idx < len(cards)):
            continue
        cards[idx]["_addline"] = 1
        cards[idx]["_addline_reason"] = str(f.get("reason") or "疑似加线")
        cards[idx].pop("_pick_reason", None)      # 三问没过 → 不进建议先看
        flagged += 1
    merged = 0
    for m in digest.get("merged") or []:
        src, dst = _safe_int(m.get("from"), -1), _safe_int(m.get("into"), -1)
        if not (0 <= src < len(cards) and 0 <= dst < len(cards)) or src == dst:
            continue
        cards[src]["_merged_into"] = dst
        cards[src]["_merge_target"] = _card_identity(cards[dst])
        cards[src]["_merge_reason"] = str(m.get("reason") or "")
        if cards[src].get("_checked") and not cards[dst].get("_checked"):
            cards[dst]["_checked"] = True
        merged += 1
    return {"groups": len(digest.get("groups") or []), "picks": max(0, picks),
            "merged": merged, "flagged": flagged,
            "gap": str(digest.get("gap") or ""),
            "summary": str(digest.get("summary") or "")}


def _public_card(card: dict) -> dict:
    """卡片对模型/历史库可见的字段（去掉 issues/sig 这类程序字段）。

    **2026-11-26 起必须含 pit/dir/gain/kind**：`card_json` 就是靠这个函数落库的，
    漏一个字段 = 重进页面后坑号丢失（分组与逐坑验收都会失效）。
    """
    return {k: card.get(k) for k in
            ("title", "body", "one_line", "why", "change", "mechanism", "cost",
             "lane", "scope", "relation", "device", "facets", "tags", "level",
             "pit", "dir", "gain", "kind")}


# 公开别名：UI 层要写 card_json，不该去碰下划线开头的函数
public_card = _public_card


# =====================================================================
# 群聊审议（2026-11-26 二期 A）：房间 / 上下文 / 解析 / 裁判
# =====================================================================
#
# 三条硬规则（老板 2026-11-26 拍板，改这个模块前先看）：
# 1. **不设限**：没有建议条数上限、没有方向禁令、没有坑数量上限。
#    一期那五条硬规矩已搬进 `task_templates.TEMPLATES["synopsis_chat"]`，
#    是**可编辑的默认建议**；程序不再追加任何内容限制。
# 2. **不折叠**：后位成员拿到前面所有消息的 `content` 原文（不摘要、不截断）。
#    唯一边界是模型窗口——超限由界面弹三选一，绝不自动删改。
# 3. **不删消息**：解析失败也保留原文；重复只标 `_duplicate`，不删卡。

CHAT_ROLES = ("member", "author", "judge", "system")
CHAT_EVAL_KINDS = ("同意", "反对", "加码", "补充")
CHAT_VERDICTS = ("采纳", "否决", "合并")

# 每位成员的「重点」（老板指定）字数上限。它**只进这一位自己的提示词**，
# 绝不写进主提示词模板——写进模板就成了全员共用，等于给所有人下同一条指令
# （2026-11-27 二期 B）。
CHAT_FOCUS_MAX = 200

# 「提案须知」字数上限（2026-11-27 老板要的「前置提示词」）：一段老板自己写的
# 思考方式，**给房间里每一位提建议的成员共用**，裁判不注入。
# 与「个人重点」分工：须知讲「该怎么想」（全员），重点讲「这一位多盯什么」（单人）。
CHAT_PRE_MAX = 1500

# 默认房间：3 位成员 + 1 位裁判（都还没选档案，由界面让老板选）
DEFAULT_CHAT_MEMBERS = 3

DEFAULT_CHAT_ROOM = {
    "version": 1,
    "members": [{"id": f"m{i}", "profile_id": 0, "fallback_profile_id": 0,
                 "focus": ""}
                for i in range(1, DEFAULT_CHAT_MEMBERS + 1)],
    "judge_profile_id": 0,
    "judge_fallback_profile_id": 0,
    "auto": False,          # 默认手动：老板点「下一位」
    "jailbreak": True,      # 本次带破甲（按各档案自己的设置）
    "base_mode": "auto",    # auto / full（底稿默认发全文）
    # 显示偏好（2026-11-27 二期 B）：默认**展开**长消息、默认**隐藏**已撤回
    "collapse_long": False,
    "show_superseded": False,
}

# 输出格式协议 / 开口诊断：**内容是模板**（`synopsis_chat_format_member` /
# `synopsis_chat_format_judge` / `synopsis_chat_diagnose`，2026-11-27 起老板可改）。
# 程序只负责「定位与追加」：协议永远排在最后，解析永远可用。
# 改动护栏见 `_channel_text()`：自定义模板缺关键标记（成员要【发言】+【建议】、
# 裁判要 V 行 + @ 总评）时回落内置默认——宁可无视自定义，也不能让解析端认不出块。


def _focus_text(raw) -> str:
    """成员「重点」归一：去空白、按字数上限截断。**永不返回 None**。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    return text[:CHAT_FOCUS_MAX]


def _pre_text(raw) -> str:
    """「提案须知」归一：去空白、按字数上限截断。**永不返回 None**。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    return text[:CHAT_PRE_MAX]


def _channel_text(store, key: str, need=()) -> str:
    """取「程序追加段」的文本：用户覆盖优先，缺关键标记时回落内置默认。

    2026-11-27：诊断要求、成员/裁判输出格式从写死改成模板（老板可改）。
    但格式协议是**解析契约**——老板把【建议】删了，卡片就整批解析不出来。
    所以 `need` 里列的标记必须全在：少一个就整段回落内置默认。
    空模板同样回落（不能因为「留空」把诊断/协议整段弄丢）。
    """
    from . import task_templates as tt
    text = tt.render(key, store).strip()
    builtin = str(tt.TEMPLATES.get(key) or "").strip()
    if not text:
        return builtin
    if need and not all(n in text for n in need):
        return builtin or text
    return text


def normalize_chat_room(raw) -> dict:
    """房间配置归一。**永不抛异常**；成员数不设上限（至少 1 位）。

    坏 JSON / 空配置回落默认 3 位（都没选档案，界面会提示选模型）。
    """
    cfg = {"version": 1,
           "members": [dict(m) for m in DEFAULT_CHAT_ROOM["members"]],
           "judge_profile_id": 0, "judge_fallback_profile_id": 0,
           "auto": False, "jailbreak": True, "base_mode": "auto",
           # 自动续写（2026-11-28 八期）：中途断开就接着写；默认关（不悄悄烧调用）
           "auto_continue": False,
           "collapse_long": False, "show_superseded": False,
           # 提案须知（2026-11-27）：老板写的一段前置提示词，注入每一位成员
           "proposer_pre": ""}
    data = raw
    if isinstance(data, str):
        s = data.strip()
        data = None
        if s:
            try:
                data = json.loads(s)
            except (TypeError, ValueError):
                data = None
    if not isinstance(data, dict):
        return cfg
    members = data.get("members")
    out: list[dict] = []
    if isinstance(members, list):
        for i, item in enumerate(members, 1):
            if not isinstance(item, dict):
                continue
            out.append({
                "id": str(item.get("id") or f"m{i}").strip() or f"m{i}",
                "profile_id": max(0, _safe_int(item.get("profile_id"), 0)),
                "fallback_profile_id": max(0, _safe_int(item.get("fallback_profile_id"), 0)),
                # 重点：旧配置没有这个键 → 回落空串（绝不能变成 None，
                # 否则界面拼提示词时会写出「None」）
                "focus": _focus_text(item.get("focus")),
            })
    if not out:
        return cfg
    # 成员 id 去重（重名会让「谁还没发言」判错）
    seen: set[str] = set()
    for i, m in enumerate(out, 1):
        if m["id"] in seen:
            m["id"] = f"m{i}"
            while m["id"] in seen:
                m["id"] = m["id"] + "_"
        seen.add(m["id"])
    cfg["members"] = out
    cfg["judge_profile_id"] = max(0, _safe_int(data.get("judge_profile_id"), 0))
    cfg["judge_fallback_profile_id"] = max(
        0, _safe_int(data.get("judge_fallback_profile_id"), 0))
    cfg["auto"] = _as_bool(data.get("auto"), False)
    cfg["auto_continue"] = _as_bool(data.get("auto_continue"), False)
    cfg["jailbreak"] = _as_bool(data.get("jailbreak"), True)
    cfg["collapse_long"] = _as_bool(data.get("collapse_long"), False)
    cfg["show_superseded"] = _as_bool(data.get("show_superseded"), False)
    # 旧配置没有这个键 → 空串（绝不能是 None，否则拼提示词会写出「None」）
    cfg["proposer_pre"] = _pre_text(data.get("proposer_pre"))
    mode = str(data.get("base_mode") or "").strip().lower()
    cfg["base_mode"] = mode if mode in ("auto", "full") else "auto"
    return cfg


def chat_role_label(role: str, member_no: int = 1, member_count: int = 1) -> str:
    """`{role}` 占位符的内容：给模型看的身份说明。"""
    if str(role or "") == "judge":
        return "裁判（只做取舍，不再提点子）"
    no = max(1, int(member_no or 1))
    if no == 1:
        # 2026-11-27：独立「找坑」删了 —— 改由每位成员开场自带诊断。
        # 第 1 位没有前人可评析，只做「诊断 + 建议」。
        return "开场：先自己诊断底稿（薄/理/平），再提建议"
    return "接着前面的发言：先补一两句你自己的诊断，再评析，再提自己的建议"


def render_pit_board(spots) -> str:
    """坑板 → `{pits}` 块。**不设数量上限、不按勾选过滤**（群聊里坑板只分组不拦）。"""
    data = normalize_spots(spots, max_pits=None, max_checked=None)
    pits = data.get("pits") or []
    if not pits:
        return "（坑板是空的：你可以自己诊断并补坑）"
    blocks: list[str] = []
    for pit in pits:
        head = (f"{pit.get('id')} {pit.get('kind') or '薄'} · "
                f"{pit.get('title') or ''}")
        if pit.get("scope"):
            head += f"（落点：{pit['scope']}）"
        lines = [head]
        if pit.get("anchor"):
            lines.append(f"  底稿原句：{pit['anchor']}")
        if pit.get("lack"):
            label = "哪里站不住" if pit.get("kind") == "理" else "现在缺什么"
            lines.append(f"  {label}：{pit['lack']}")
        if pit.get("effect"):
            lines.append(f"  读者会失去什么：{pit['effect']}")
        dirs = [str(d) for d in (pit.get("dirs") or []) if str(d).strip()]
        if dirs:
            lines.append("  方向：" + " / ".join(dirs))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _msg_meta(msg: dict) -> dict:
    raw = (msg or {}).get("meta_json")
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _msg_items(msg: dict) -> list:
    raw = (msg or {}).get("items_json")
    if isinstance(raw, list):
        return raw
    try:
        data = json.loads(raw or "[]")
        return data if isinstance(data, list) else []
    except (TypeError, ValueError):
        return []


# ---------- 已撤回（软撤回，2026-11-27 二期 B）----------
#
# 「撤回并从这条重跑」= **只打标记，一行都不删**：
#   * 消息：`meta_json["superseded"] = True`（原文仍逐字留在库里）
#   * 卡片：`card_json["_superseded"] = True` + `selected=0` + `selectable=0`
# 所有提示词只排未撤回的消息/卡片；消息区默认隐藏，卡片可用筛选翻出来看。

def is_superseded_msg(msg) -> bool:
    """这条消息是否已被撤回（软撤回：数据还在，只是不再参与上下文）。"""
    return bool(_msg_meta(msg or {}).get("superseded"))


def is_superseded_card(card) -> bool:
    return bool((card or {}).get("_superseded"))


def superseded_from(messages, message_id: int) -> list[int]:
    """从这条（含）到末尾该标已撤回的消息 id 列表。

    找不到这个 id（比如那条没落库成功）就返回空表——**绝不猜**、绝不误伤别人。
    系统气泡不参与（它不在时间线里，也没有 id）。
    """
    mid = _safe_int(message_id, 0)
    if not mid:
        return []
    rows = [m for m in (messages or []) if isinstance(m, dict)]
    start = next((i for i, m in enumerate(rows)
                  if _safe_int(m.get("id"), 0) == mid), -1)
    if start < 0:
        return []
    out: list[int] = []
    for msg in rows[start:]:
        if str(msg.get("role") or "") == "system":
            continue
        got = _safe_int(msg.get("id"), 0)
        if got and got not in out:
            out.append(got)
    return out


def mark_superseded_cards(cards, message_ids) -> int:
    """把属于这些发言的卡标成已撤回：`_superseded=1` + 不勾 + 不可勾。

    返回改了几张。**一张都不删**（老板 2026-11-27 明确要求：数据保留、卡片保留）。
    """
    ids = {_safe_int(x, 0) for x in (message_ids or []) if _safe_int(x, 0)}
    if not ids:
        return 0
    changed = 0
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        if _safe_int(card.get("message_id"), 0) not in ids:
            continue
        card["_superseded"] = 1
        card["_checked"] = False
        card["selectable"] = 0
        changed += 1
    return changed


def superseded_message_ids(messages) -> set[int]:
    """已撤回消息的 id 集合（恢复批次时用来给卡片补标）。"""
    out: set[int] = set()
    for msg in messages or []:
        if not isinstance(msg, dict) or not is_superseded_msg(msg):
            continue
        mid = _safe_int(msg.get("id"), 0)
        if mid:
            out.add(mid)
    return out



# ---------- 轮次（2026-11-27 三期 + 七期归档）----------
#
# 一轮 = 全部成员各说一次 + 裁判判一次。「再来一轮」从第 1 位重新开始。
#
# **两种轮次**（2026-11-28 七期）：
# * 「进行中」：这一轮还没吸收进总纲 → 下一轮接着带它的原文（不摘要、不折叠）；
# * 「已归档」：这一轮的点子**已经吸收进总纲** → 这一轮结束。下一轮是**全新的**，
#   它的发言原文不再逐条带上（那正是老板说的「那么多文字信息」），只留一段
#   `format_handoff` 生成的压缩前情（每轮结论 + 已写进总纲/已否决的清单）。
#
# 归档边界只存一个整数：`closed_round`（吸收时那一轮的轮次；0 = 还没归档过）。
# 它由界面存进 `idea_batches.extra_json["chat"]["closed_round"]`。
#
# 数据只靠 `meta_json["round"]`（从 1 起）——零 schema 变更，旧消息没有这个键
# 就当第 1 轮（那时确实只有一轮）。

CHAT_ROUND_MAX = 999     # 纯防御：meta 里写了离谱数字也不认（不是业务上限）


def chat_round_of(msg) -> int:
    """这条消息属于第几轮。旧消息没有 `meta.round` → 1。"""
    raw = _safe_int(_msg_meta(msg or {}).get("round"), 1)
    return max(1, min(CHAT_ROUND_MAX, raw or 1))


def chat_round_archived(round_no, closed_round: int = 0) -> bool:
    """这一轮是不是**已归档**（吸收进总纲之后，原文不再进上下文）。

    `closed_round = 0` → 一轮都没归档过（旧批次与「边挖边接着说」的情况）。
    """
    closed = min(CHAT_ROUND_MAX, max(0, _safe_int(closed_round, 0)))
    if closed <= 0:
        return False
    return max(1, min(CHAT_ROUND_MAX, _safe_int(round_no, 1) or 1)) <= closed


def chat_msg_archived(msg, closed_round: int = 0) -> bool:
    """这条消息属于已归档的轮次吗。"""
    return chat_round_archived(chat_round_of(msg or {}), closed_round)


def chat_archive_bounds(messages, closed_round: int = 0) -> dict:
    """某一次吸收把哪些轮次关掉了（界面写状态行用，纯展示信息）。"""
    closed = min(CHAT_ROUND_MAX, max(0, _safe_int(closed_round, 0)))
    rounds: list[int] = []
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") == "system":
            continue
        rnd = chat_round_of(msg)
        if closed and rnd <= closed and rnd not in rounds:
            rounds.append(rnd)
    return {"closed_round": closed, "rounds": sorted(rounds)}


def is_archived_card(card) -> bool:
    """这张卡所属的那一轮已经归档（吸收进总纲了）。"""
    return bool((card or {}).get("_archived"))


def mark_archived_cards(cards, messages, closed_round: int = 0) -> int:
    """把属于已归档轮次的卡标成 `_archived=1` 并取消勾选。返回改了几张。

    **按消息轮次算，不靠卡片自己记的标记**：吸收之后重进页面、或旧批次升级上来，
    只要 `closed_round` 在，归谁管就是确定的（`message_id` 是卡片回溯轮次的唯一线索）。
    `_archived` 只是给界面看的一层缓存，随时可以重算（幂等）。
    """
    closed = min(CHAT_ROUND_MAX, max(0, _safe_int(closed_round, 0)))
    if closed <= 0:
        return 0
    msg_rounds = {_safe_int(m.get("id"), 0): chat_round_of(m)
                  for m in (messages or []) if isinstance(m, dict)}
    changed = 0
    for card in cards or []:
        if not isinstance(card, dict) or is_superseded_card(card):
            continue
        rnd = msg_rounds.get(_safe_int(card.get("message_id"), 0), 0)
        if not rnd or rnd > closed:
            continue
        if not card.get("_archived"):
            changed += 1
        card["_archived"] = 1
        card["_checked"] = False
    return changed


def clear_archived_cards(cards) -> int:
    """撤销归档标记（回滚本批时用：总纲退回去了，那一轮又回到「进行中」）。"""
    n = 0
    for card in cards or []:
        if isinstance(card, dict) and card.get("_archived"):
            card.pop("_archived", None)
            n += 1
    return n



def chat_current_round(messages) -> int:
    """当前是第几轮 = **未撤回**消息里最大的 round（没有消息 → 1）。

    已撤回的发言不算：从第 1 轮裁判处重跑后，第 2 轮那几条都撤回了，
    当前轮次必须回到第 1 轮，否则会白开一个第 3 轮。
    """
    best = 1
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") == "system":
            continue
        if is_superseded_msg(msg):
            continue
        best = max(best, chat_round_of(msg))
    return best


def chat_round_has_judge(messages, round_no: int = 0) -> bool:
    """这一轮有没有**有效**的裁判结论（缺省 = 当前轮）。

    2026-11-27 五期 b：裁判消息存在但**没判出东西**（`meta.judge_error` 非空 ——
    模型拒答 / 没按 V 行输出）不算判完。老板实测：「请裁判这一步失败了，结果直接
    跳到下一步：开第二轮」——一个字都没判就换轮，等于白开一轮、白烧一次调用。
    原文仍留在气泡里（不丢原文），重试就是再点一次「下一步」。
    """
    rnd = int(round_no or 0) or chat_current_round(messages)
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") != "judge":
            continue
        if is_superseded_msg(msg):
            continue
        if chat_round_of(msg) != rnd:
            continue
        if str(_msg_meta(msg).get("judge_error") or "").strip():
            continue                     # 裁判失败：这一轮还没判完
        return True
    return False


def chat_round_judge_failed(messages, round_no: int = 0) -> bool:
    """这一轮有没有「失败的裁判」（有失败、且没有有效的）→ 按钮该写「重试裁判」。

    只给界面挑文案用，不参与轮次推进；推进一律看 `chat_round_has_judge`。
    """
    rnd = int(round_no or 0) or chat_current_round(messages)
    failed = False
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") != "judge":
            continue
        if is_superseded_msg(msg) or chat_round_of(msg) != rnd:
            continue
        if str(_msg_meta(msg).get("judge_error") or "").strip():
            failed = True
            continue
        return False                     # 有一条有效结论就不算「失败待重试」
    return failed


def chat_open_round(messages, closed_round: int = 0) -> int:
    """现在**正在开的**是第几轮（界面「第 N 轮」与「下一步」的唯一口径）。

    = `chat_current_round`；但如果它已经归档（`<= closed_round`），说明这一轮收工了，
    当前就是归档边界的下一轮（哪怕还没有任何消息）。
    """
    cur = chat_current_round(messages)
    closed = min(CHAT_ROUND_MAX, max(0, _safe_int(closed_round, 0)))
    if closed and cur <= closed:
        return min(CHAT_ROUND_MAX, closed + 1)
    return cur


def chat_pending_round(messages, closed_round: int = 0) -> int:
    """下一条**成员**发言属于第几轮。

    本轮还没有**有效**裁判 → 留在本轮（成员可以接着补）；本轮已经判完 → 开下一轮。
    「请裁判」永远留在当前轮（裁判不自己往下一轮跳）。**裁判失败（`judge_error`）
    也按「没判完」算**，成员重新发言仍落在本轮，不会白开一轮。

    `closed_round`（2026-11-28 七期）：吸收之后，归档那一轮**已经结束**——哪怕它没
    请过裁判（老板直接勾卡吸收），下一条发言也必须落到下一轮，否则会被当成已归档
    消息直接掉出上下文。
    """
    cur = chat_open_round(messages, closed_round)
    return cur + 1 if chat_round_has_judge(messages, cur) else cur


def chat_round_cost(messages, round_no: int = 0) -> dict:
    """某一轮的花费（按币种分组，绝不混算）。缺省 = 当前轮。

    数据源与左栏「总花费」同一份（`idea_messages.cost_json`），
    所以「本轮 + 之前各轮 = 总花费」永远对得上。

    **已撤回的消息也算钱**：那一次调用真的发出去了、真的扣了费，
    只是它的内容不再进上下文（2026-11-27 三期）。
    """
    rnd = int(round_no or 0) or chat_current_round(messages)
    total: dict = {}
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") == "system":
            continue
        if chat_round_of(msg) != rnd:
            continue
        total = merge_chat_cost(total, chat_cost(msg.get("cost_json")))
    return total


def _msg_who(msg: dict) -> str:
    """消息头里的发言者：「第 2 位成员 · 乙模型」/「老板插话」/「裁判」。"""
    role = str((msg or {}).get("role") or "member")
    meta = _msg_meta(msg)
    if role == "author":
        return "老板插话"
    if role == "judge":
        model = str((msg or {}).get("profile_model") or "")
        return "裁判" + (f" · {model}" if model else "")
    no = _safe_int(meta.get("member_no"), 0)
    model = str((msg or {}).get("profile_model") or "")
    head = f"第 {no} 位成员" if no else "成员"
    return head + (f" · {model}" if model else "")


def _quote_block(msg: dict) -> str:
    """老板引用的卡 / 坑：原文进上下文（引用卡全文，不靠编号猜）。"""
    quote = _msg_meta(msg).get("quote")
    if not isinstance(quote, dict):
        return ""
    kind = str(quote.get("kind") or "")
    if kind == "card":
        title = str(quote.get("title") or "")
        body = str(quote.get("body") or "")
        seq = _safe_int(quote.get("seq"), 0)
        head = f"（引用：第 {seq} 条《{title}》" if seq else f"（引用：《{title}》"
        return head + (f"\n引用原文：{body}）" if body else "）")
    if kind == "pit":
        pid = str(quote.get("id") or "")
        title = str(quote.get("title") or "")
        anchor = str(quote.get("anchor") or "")
        lack = str(quote.get("lack") or "")
        parts = [f"（引用坑：{pid} {title}".rstrip()]
        if anchor:
            parts.append(f"底稿原句：{anchor}")
        if lack:
            parts.append(f"现在缺什么：{lack}")
        return "\n".join(parts) + "）"
    if kind == "msg":
        # 引用整条发言：只给编号与位置（全文本来就在上面的时间线里，
        # 再抄一遍等于把上下文翻倍 —— 这不是「折叠」，是不重复喂同一段）
        seq = _safe_int(quote.get("seq"), 0)
        who = str(quote.get("who") or "某条发言")
        return (f"（引用：第 {seq} 条 · {who} 的整条发言；全文见上文第 {seq} 条）"
                if seq else f"（引用：{who} 的整条发言）")
    return ""


# 占位文案（2026-11-29 改）：旧文案「还没有人发言」「暂无」会被模型当成
# 「没有任何前置消息」复述出来，让老板误以为坑板没发到（实测 2026-11-29，
# 体育生健身批次第一条发言）。新文案明说「不是漏发上下文」+「用户指定的坑
# 就是老板提前指定的重点」，一石二鸟：既堵复述误会，又抬老板 goal 的权重。
CHAT_NO_PRIOR = ("（还没有成员发言——你是第一位开口的；底稿与【坑板】就是全部"
                 "开工依据，这不是漏发了上下文）")
CHAT_NO_PRIOR_FRESH = ("（本轮还没有成员发言——你是这一轮第一位开口的；"
                       "上面的前情、底稿与【坑板】就是全部开工依据）")
CHAT_NO_AUTHOR = ("（老板没有额外插话；【坑板】里「用户指定」的坑就是老板提前"
                  "指定的重点，优先照着挖）")


def format_chat_timeline(messages, *, exclude_ids=None,
                         since_round: int = 0) -> tuple[str, list[int]]:
    """把前面的消息按**原文**排成上下文。返回 (文本, 被手动排除的条号)。

    - 一条都不摘要、不截断：`content` 原样贴；
    - `since_round`（2026-11-28 七期）：只带**这一轮之后**的发言。吸收了的那几轮
      （`round <= since_round`）已经写进总纲，原文不再逐条带上来 —— 这是老板要的
      「全新一轮」；那几轮的结论由 `format_handoff` 压成一段前情，接在这里。
      `since_round = 0` = 全部（旧行为）；
    - **条号只在带上去的发言里数**（与已撤回同一条规矩）：老板引用「第 3 条」
      与模型看到的「第 3 条」永远是同一条；
    - 老板插话也在这条时间线里（标【老板插话】），另有一份在 `{author}` 块里
      —— 重复是故意的：要求下一位开头回应；
    - `exclude_ids` 只影响本次调用（界面在窗口超限时让老板手动选），**不删库**。
    """
    excluded = {int(x) for x in (exclude_ids or set()) if str(x).strip()}
    since = min(CHAT_ROUND_MAX, max(0, _safe_int(since_round, 0)))
    blocks: list[str] = []
    skipped: list[int] = []
    archived = 0
    n = 0
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        if str(msg.get("role") or "") == "system":
            continue
        if is_superseded_msg(msg):
            continue                     # 已撤回：连编号都不占（与页面编号一致）
        if since and chat_msg_archived(msg, since):
            archived += 1                # 已归档：原文不带（连编号都不占）
            continue
        content = str(msg.get("content") or "")
        if not content.strip():
            continue
        n += 1
        mid = _safe_int(msg.get("id"), 0)
        if mid and mid in excluded:
            skipped.append(n)
            continue
        quote = _quote_block(msg)
        # 条号 + 轮次 + 发言者：同一轮的边界一眼可见，旧轮原文照样逐字在后面
        block = (f"【第 {n} 条 · 第 {chat_round_of(msg)} 轮 · {_msg_who(msg)}】\n{content}")
        if quote:
            block += "\n" + quote
        blocks.append(block)
    if not blocks:
        return (CHAT_NO_PRIOR_FRESH if archived else CHAT_NO_PRIOR), skipped
    text = "\n\n".join(blocks)
    if skipped:
        nums = "、".join(str(x) for x in skipped)
        text = (f"（注意：本次因上下文窗口，作者手动选择不带第 {nums} 条发言；"
                f"这是作者的选择，不是程序裁剪）\n\n" + text)
    return text, skipped


def format_author_block(messages, *, exclude_ids=None, since_round: int = 0) -> str:
    """`{author}`：老板插话汇总（最高优先，要求下一位开头回应）。

    `since_round` 与时间线同口径：已归档轮次的插话已经被吸收消化过，
    全新一轮不再重复投喂（否则「全新」就名不副实）。
    """
    excluded = {int(x) for x in (exclude_ids or set()) if str(x).strip()}
    since = min(CHAT_ROUND_MAX, max(0, _safe_int(since_round, 0)))
    lines: list[str] = []
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") != "author":
            continue
        if is_superseded_msg(msg):
            continue
        if since and chat_msg_archived(msg, since):
            continue
        mid = _safe_int(msg.get("id"), 0)
        if mid and mid in excluded:
            continue
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        quote = _quote_block(msg)
        block = content + ("\n" + quote if quote else "")
        lines.append(block)
    return "\n\n".join(lines) if lines else CHAT_NO_AUTHOR


# 前情摘要的字数上限（2026-11-28 七期）：它是**压缩**，不是把原文换个标题再喂一遍。
# 超了按条截断（先砍清单条数，不砍每轮的结论），保证「全新一轮」不会又变成一坨字。
CHAT_HANDOFF_MAX_CHARS = 2600
CHAT_HANDOFF_MAX_ITEMS = 10


def _brief(text: str, limit: int = 60) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


def format_handoff(messages, cards, closed_round: int = 0) -> str:
    """已归档轮次的**压缩前情**：每轮结论 + 已经定案的点子清单。

    老板原话（2026-11-28）：「总纲已经吸收了点子，那么这一轮应该就自动结束了，
    接下来我要开启的就是不带这一轮的那么多文字信息的全新的下一轮」。

    所以这里绝不放原文，只放三样东西：
    1. 每一轮的裁判结论（采纳/否决/合并计数 + 总评 + 缺口）；
    2. 已经写进总纲的点子（标题 + 一句话，避免下一轮重提同一件事）；
    3. 已经被否决的点子（标题 + 理由，避免下一轮又把死路走一遍）。

    无卡 / 无消息 / `closed_round=0` → 返回空串（调用方不注入空块）。
    """
    closed = min(CHAT_ROUND_MAX, max(0, _safe_int(closed_round, 0)))
    if closed <= 0:
        return ""
    msgs = [m for m in (messages or []) if isinstance(m, dict)]
    msg_rounds = {_safe_int(m.get("id"), 0): chat_round_of(m) for m in msgs
                  if _safe_int(m.get("id"), 0)}
    # 每轮结论（同一轮重判以最后一条有效结论为准）
    per_round: dict[int, dict] = {}
    for msg in msgs:
        if str(msg.get("role") or "") != "judge" or is_superseded_msg(msg):
            continue
        rnd = chat_round_of(msg)
        if rnd > closed:
            continue
        meta = _msg_meta(msg)
        if str(meta.get("judge_error") or "").strip():
            continue                     # 裁判失败的那次不算结论
        counts = {"采纳": 0, "否决": 0, "合并": 0}
        for v in (meta.get("verdicts") or []):
            kind = str((v or {}).get("verdict") or "")
            if kind in counts:
                counts[kind] += 1
        per_round[rnd] = {"counts": counts,
                          "summary": _brief(meta.get("summary"), 80),
                          "gap": _brief(meta.get("gap"), 80)}
    done: list[str] = []
    rejected: list[str] = []
    adopted_only: list[str] = []
    for card in cards or []:
        if not isinstance(card, dict) or is_superseded_card(card):
            continue
        rnd = msg_rounds.get(_safe_int(card.get("message_id"), 0), 0)
        if not rnd or rnd > closed:
            continue                     # 没法判断归属的卡不进前情（宁可少说）
        title = _brief(card.get("title"), 40)
        if not title:
            continue
        verdict = str(card.get("_verdict") or "")
        if card.get("_applied"):
            done.append(title + ("——" + _brief(card.get("one_line")
                                                or card.get("body"), 50)
                                 if (card.get("one_line") or card.get("body")) else ""))
        elif verdict == "采纳":
            adopted_only.append(title)
        elif verdict == "否决":
            reason = _brief(card.get("_verdict_reason"), 50)
            rejected.append(title + ("——" + reason if reason else ""))
    rounds = sorted(per_round)
    if not (rounds or done or adopted_only or rejected):
        return ""
    head = (f"【前情（第 {rounds[0] if rounds else 1}–{closed} 轮已归档：那些发言的原文"
            "不再带上来，只留这一段结论）】"
            if closed > 1 else "【前情（第 1 轮已归档：那些发言的原文不再带上来，只留这一段结论）】")
    lines = [head]
    for rnd in rounds:
        info = per_round[rnd]
        c = info["counts"]
        bits = [f"第 {rnd} 轮：采纳 {c['采纳']} · 否决 {c['否决']} · 合并 {c['合并']}"]
        if info["summary"]:
            bits.append(f"总评：{info['summary']}")
        if info["gap"]:
            bits.append(f"缺口：{info['gap']}")
        lines.append("；".join(bits))
    if done:
        lines.append("已经写进总纲的点子（照这个往下走，重提同一件事价值不大）：")
        lines += [f"  {i}. {x}" for i, x in enumerate(done[:CHAT_HANDOFF_MAX_ITEMS], 1)]
        if len(done) > CHAT_HANDOFF_MAX_ITEMS:
            lines.append(f"  …（还有 {len(done) - CHAT_HANDOFF_MAX_ITEMS} 条，略）")
    if rejected:
        lines.append("已经被否决的点子（除非有新的理由，别再提）：")
        lines += [f"  {i}. {x}" for i, x in enumerate(rejected[:CHAT_HANDOFF_MAX_ITEMS], 1)]
        if len(rejected) > CHAT_HANDOFF_MAX_ITEMS:
            lines.append(f"  …（还有 {len(rejected) - CHAT_HANDOFF_MAX_ITEMS} 条，略）")
    if adopted_only:
        lines.append("已采纳但这次没写进总纲（要提就提更具体的做法）：")
        lines += [f"  {i}. {x}" for i, x in enumerate(adopted_only[:CHAT_HANDOFF_MAX_ITEMS], 1)]
    text = "\n".join(lines)
    if len(text) > CHAT_HANDOFF_MAX_CHARS:
        text = text[:CHAT_HANDOFF_MAX_CHARS].rstrip() + "\n…（前情过长，已截断）"
    return text


def format_author_notes(messages, *, exclude_ids=None) -> str:
    """吸收反馈里的「老板在本轮说过」：原话照抄，不摘要、不挑拣。

    老板的插话是最硬的取舍依据（「第三卷要删掉」「别加新人物」），吸收时必须带上，
    否则模型会按自己的偏好改。没有插话就返回空串（一期批次不受影响）。
    """
    excluded = {int(x) for x in (exclude_ids or set()) if str(x).strip()}
    lines: list[str] = []
    for msg in messages or []:
        if not isinstance(msg, dict) or str(msg.get("role") or "") != "author":
            continue
        if is_superseded_msg(msg):
            continue
        mid = _safe_int(msg.get("id"), 0)
        if mid and mid in excluded:
            continue
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        quote = _quote_block(msg)
        lines.append(content + ("\n" + quote if quote else ""))
    if not lines:
        return ""
    return ("老板在本轮说过（最高优先，照这个取舍；下面每条点子的做法若与它冲突，"
            "以老板为准）：\n" + "\n\n".join(f"- {x}" for x in lines))


def format_cards_for_judge(cards) -> str:
    """`{cards}`：全部建议卡（编号从 1 起、正文全文、不截断）。

    **已撤回的卡不进清单**（2026-11-27 二期 B）：清单编号就是裁判写 V 行的编号，
    页面在调用前也会先剔除已撤回卡——两边都不许让编号错位。
    """
    cards = [c for c in (cards or []) if c and not is_superseded_card(c)]
    if not cards:
        return "（还没有建议卡）"
    blocks: list[str] = []
    for i, card in enumerate(cards, 1):
        pit = str(card.get("pit") or "")
        head = f"{i}. "
        tags = "/".join(x for x in (pit or "未分坑", str(card.get("dir") or ""),
                                    str(card.get("kind") or "")) if x)
        head += f"[{tags}] {card.get('title') or ''}"
        meta = "/".join(x for x in (str(card.get("level") or ""),
                                    str(card.get("scope") or "")) if x)
        if meta:
            head += f"（{meta}）"
        who = str(card.get("officer_name") or "")
        if who:
            head += f" —— {who}"
        body = str(card.get("body") or card.get("mechanism") or "")
        block = head + (f"\n   {body}" if body else "")
        if card.get("gain"):
            block += f"\n   效果：{card['gain']}"
        if card.get("_duplicate"):
            block += "\n   （与其他建议重复，已标出但保留）"
        blocks.append(block)
    return "\n\n".join(blocks)


def build_chat_prompt(store, *, role: str = "member", member_no: int = 1,
                      member_count: int = 1, base: str = "", spots=None,
                      messages=None, cards=None, exclude_ids=None,
                      focus: str = "", round_no: int = 1,
                      proposer_pre: str = "", closed_round: int = 0,
                      all_cards=None) -> str:
    """渲染群聊任务：主提示词（可被老板整段改）+ **程序追加的输出格式协议**。

    护栏（自定义模板漏写
    `{base}` / `{prior}` / `{author}` 时，底稿、前面发言、老板插话会被整体丢掉
    —— 一旦发生就用内置默认模板重渲一次。宁可无视自定义，也不能让上下文丢失。

    不折叠：`{prior}` 是前面消息的 `content` 原文拼接；这里不做任何截断。

    `focus` = **这一位**成员的重点（老板指定）。它由程序追加在协议之前，
    **只给成员、绝不给裁判**，也绝不写进主提示词模板——写进模板就成了全员共用，
    等于替所有人下了同一条指令（2026-11-27 二期 B）。

    `round_no`（2026-11-27 三期）：第几轮。只在第 2 轮起追加一行程序说明
    （「前面每一轮的全部发言与裁判结论都在上面」）——它不是内容限制，
    也不改模板；第 1 轮提示词与二期完全一致。

    `closed_round`（2026-11-28 七期）：吸收之后归档到第几轮。`>0` 时时间线只带
    **之后**的发言，并在 {prior} 开头贴一段 `format_handoff` 的压缩前情
    （每轮结论 + 已写进总纲/已否决的清单）——「全新一轮」就是靠它实现的。
    `all_cards` 是**未筛过的全部卡**（裁判只拿到本轮卡，但前情要认出已归档的卡）。

    `proposer_pre`（2026-11-27）：「提案须知」——老板写的一段前置提示词，
    讲「该怎么想」。**只追加给提建议的成员、绝不发给裁判**；与 `focus` 的分工是
    「全员共用（须知） / 单人追加（重点）」。同样由程序追加，不写进主提示词模板。
    """
    from . import task_templates as tt
    is_judge = str(role or "") == "judge"
    rnd = max(1, min(CHAT_ROUND_MAX, _safe_int(round_no, 1) or 1))
    closed = min(CHAT_ROUND_MAX, max(0, _safe_int(closed_round, 0)))
    data = normalize_spots(spots, max_pits=None, max_checked=None)
    prior_text, _skipped = format_chat_timeline(messages, exclude_ids=exclude_ids,
                                                since_round=closed)
    if closed:
        handoff = format_handoff(messages,
                                 all_cards if all_cards is not None else cards,
                                 closed)
        if handoff:
            prior_text = handoff + "\n\n" + prior_text
    author_text = format_author_block(messages, exclude_ids=exclude_ids,
                                      since_round=closed)
    params = {
        "role": chat_role_label("judge" if is_judge else "member",
                                member_no, member_count),
        "member_no": str(max(1, int(member_no or 1))),
        "member_count": str(max(1, int(member_count or 1))),
        "base": str(base or "").strip() or "（未提供底稿）",
        "core": str(data.get("core") or "").strip() or "（未指定）",
        "keep": str(data.get("keep") or "").strip() or "（未指定）",
        "pits": render_pit_board(data),
        "prior": prior_text,
        "author": author_text,
        "cards": format_cards_for_judge(cards),
    }
    key = "synopsis_chat_judge" if is_judge else "synopsis_chat"
    text = tt.render(key, store, **params)

    need = []
    if str(base or "").strip() and params["base"] not in text:
        need.append("base")
    if prior_text not in (CHAT_NO_PRIOR, CHAT_NO_PRIOR_FRESH) and prior_text not in text:
        need.append("prior")
    if author_text != CHAT_NO_AUTHOR and author_text not in text:
        need.append("author")
    if params["pits"] not in text:
        need.append("pits")
    if is_judge and cards and params["cards"] not in text:
        need.append("cards")
    if need:
        builtin = tt.TEMPLATES.get(key, "")
        if builtin:
            text = tt.fill_placeholders(builtin, **params)
    note = _channel_text(
        store, "synopsis_chat_format_judge" if is_judge else "synopsis_chat_format_member",
        need=("@ 总评", "V ") if is_judge else ("【发言】", "【建议】"))
    blocks = [text.rstrip()]
    if rnd > 1 and closed:
        # 归档之后的新一轮（2026-11-28 七期）：上下文是**清空重来**的
        blocks.append(
            f"【轮次】第 {rnd} 轮（全新一轮）：第 1–{closed} 轮已经归档——它们的点子"
            "已经吸收进上面的底稿，那些发言的原文不再带上来（只留【前情】里的结论）。"
            "底稿是吸收之后的最新版，请按这一版重新判断，不要把已经写进去的东西再提一遍。")
    elif rnd > 1:
        # 只说明「这是第几轮、前面原文都在上面」——不加任何内容限制、不摘要
        blocks.append(
            f"【轮次】第 {rnd} 轮：本房间前面已经开过 {rnd - 1} 轮，每一轮的**全部发言**"
            "与当轮裁判结论都原文在上面的时间线里（未摘要、未折叠）。"
            "你可以接着已有结论往下挖，也可以推翻前面某一轮的判断。")
    if not is_judge:
        blocks.append(_channel_text(store, "synopsis_chat_diagnose"))
    pre_text = "" if is_judge else _pre_text(proposer_pre)
    if pre_text:
        blocks.append("【提案须知（老板给全体提案成员的前置提示词）】\n" + pre_text)
    focus_text = "" if is_judge else _focus_text(focus)
    if focus_text:
        blocks.append("【这位成员的重点（老板指定）】\n" + focus_text)
    blocks.append(note)
    return "\n\n".join(blocks)


# ---------- 解析 ----------

_CHAT_HEAD_RE = re.compile(r"^\s*(?:#{1,4}\s*)?[【\[]\s*([^】\]]{1,16})\s*[】\]]\s*[:：]?\s*$")
_CHAT_PIT_HEAD_WORDS = ("新坑", "补坑", "坑")
_CHAT_EVAL_HEAD_WORDS = ("评析", "评价", "E 行", "E行", "回应")
_CHAT_CARD_HEAD_WORDS = ("建议", "卡片", "json", "JSON", "点子")


def _split_chat_sections(text: str) -> list[tuple[str, str]]:
    """按【发言】/【新坑】/【评析】/【建议】这类标题切段；标题前的内容归「__pre__」。"""
    out: list[tuple[str, str]] = []
    name = "__pre__"
    buf: list[str] = []
    for line in str(text or "").splitlines():
        m = _CHAT_HEAD_RE.match(line)
        if m:
            body = "\n".join(buf).strip()
            if body or name != "__pre__":
                out.append((name, body))
            name = m.group(1).strip()
            buf = []
            continue
        buf.append(line)
    body = "\n".join(buf).strip()
    if body or name != "__pre__":
        out.append((name, body))
    return out


def _section_text(sections, words) -> str:
    picked = []
    for name, body in sections:
        low = str(name or "")
        if any(w in low for w in words) and body.strip():
            picked.append(body.strip())
    return "\n\n".join(picked)


def _json_array_closed(text: str) -> bool:
    """粗判**是否存在闭合的 JSON 数组**（用于给气泡打「被截断」标；不参与解析）。

    拼接稿（截断残稿 + 续写重写份）里第一个 `[` 是残稿的断数组，按第一个 `[`
    判会把重写份里已完整的数组误判成截断——模型明明重写完了，气泡还挂
    「没写完」标、亮「续写」按钮（2026-11-29 线上事故）。改为扫所有 `[` 起点，
    任一闭合即算闭合。
    """
    s = str(text or "")
    start = s.find("[")
    if start < 0:
        return False
    i = start
    while i >= 0:
        depth = 0
        in_str = False
        esc = False
        for ch in s[i:]:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth <= 0:
                    return True
        i = s.find("[", i + 1)
    return False


def parse_chat_message(text: str, *, base: str = "") -> dict:
    """解析一条群聊发言。**永不抛异常**，也**不丢原文**。

    返回：
      content  —— 模型原始输出（逐字，落库就是它）
      spots    —— 这条新补的坑 + 可能的 @ 核心 / K 不能动（**不限数量**）
      cards    —— 解析出的建议卡（jsonx 能从截断 JSON 里抢救前面的完整卡）
      evals    —— E 行（对前面建议的同意/反对/加码）
      json_ok  —— JSON 数组是否闭合（false = 可能被截断）
      error    —— 只有「整条空白」才算致命；解析不出卡片只进 warn
    """
    raw = str(text or "")
    out = {"content": raw, "spots": normalize_spots(None, max_pits=None,
                                                    max_checked=None),
           "cards": [], "evals": [], "json_ok": False, "has_json": False,
           "error": "", "warn": []}
    if not raw.strip():
        out["error"] = "输出为空"
        return out

    sections = _split_chat_sections(raw)
    pit_text = _section_text(sections, _CHAT_PIT_HEAD_WORDS)
    eval_text = _section_text(sections, _CHAT_EVAL_HEAD_WORDS)
    card_text = _section_text(sections, _CHAT_CARD_HEAD_WORDS)

    # --- 坑：优先只看【新坑】段；没有该段就扫全文（第 1 位的诊断可能在开头）---
    parsed_spots = parse_spots(pit_text or raw, base=base, limit=None)
    core_extra = parse_spots(raw, base=base, limit=None)
    spots = normalize_spots({"core": parsed_spots.get("core") or core_extra.get("core") or "",
                             "keep": parsed_spots.get("keep") or core_extra.get("keep") or "",
                             "pits": parsed_spots.get("pits") or []},
                            max_pits=None, max_checked=None)
    out["spots"] = spots
    if parsed_spots.get("warn"):
        out["warn"].extend(str(w) for w in parsed_spots["warn"]
                           if "只保留前" not in str(w) and "不到 3 个坑" not in str(w))

    # --- E 行 ---
    out["evals"] = parse_evals(eval_text or raw)

    # --- 建议卡：优先【建议】段；否则找围栏 JSON；再否则全文抢救 ---
    candidates = [card_text] if card_text else []
    for block in _fenced_json_blocks(raw):
        if block not in candidates:
            candidates.append(block)
    candidates.append(raw)
    parsed_cards = {"cards": [], "error": "没有找到 JSON 数组", "warn": []}
    for cand in candidates:
        if not str(cand or "").strip():
            continue
        got = parse_cards(cand)
        if got.get("cards"):
            parsed_cards = got
            out["has_json"] = True
            out["json_ok"] = _json_array_closed(cand)
            break
        if not parsed_cards.get("cards") and got.get("error"):
            parsed_cards = got
    out["cards"] = list(parsed_cards.get("cards") or [])
    if parsed_cards.get("warn"):
        out["warn"].extend(str(w) for w in parsed_cards["warn"])
    if not out["cards"]:
        # 解析不出卡片不是「消息失败」：正文、E 行、坑都还在，卡片面板照常可用
        out["warn"].append(
            "这条没解析出建议 JSON（原文已完整保留）："
            + str(parsed_cards.get("error") or "没有数组"))
    return out


def _fenced_json_blocks(text: str) -> list[str]:
    """取出 ```json ... ``` / ``` ... ``` 围栏块（没有就返回空）。"""
    blocks = re.findall(r"```(?:json|JSON)?\s*\n([\s\S]*?)```", str(text or ""))
    return [b.strip() for b in blocks if b.strip()]


def parse_evals(text: str) -> list[dict]:
    """E 行：`E 3｜同意｜理由` → [{idx, kind, reason}]（idx 0-based）。"""
    out: list[dict] = []
    for raw in str(text or "").splitlines():
        line = raw.strip().lstrip("-*· ").strip().replace("｜", "|")
        if not line:
            continue
        m = re.match(r"^[EＥe]\s*(\d+)\s*[.、:：]?\s*(.*)$", line)
        if not m:
            continue
        num = _safe_int(m.group(1), 0)
        if num <= 0:
            continue
        rest = m.group(2).strip()
        parts = [p.strip() for p in rest.split("|") if p.strip()]
        kind = ""
        reason = ""
        for part in parts:
            if not kind and any(k in part for k in CHAT_EVAL_KINDS):
                for k in CHAT_EVAL_KINDS:
                    if k in part:
                        kind = k
                        break
                continue
            if part and not reason:
                reason = part
        out.append({"idx": num - 1, "kind": kind or "补充",
                    "reason": reason or rest[:120]})
    return out


def parse_verdicts(text: str, card_count: int = 0) -> dict:
    """解析裁判的 V 行。**永不抛异常**；认不出任何行 → error（卡片照常可用）。

      V 3｜采纳｜理由
      V 4｜否决｜理由
      V 5｜合并到 12｜理由
      ! P1：缺口一句话
      @ 总评：一句话
    编号越界/重复忽略；截断时前面已判的行仍然有效。
    """
    out = {"verdicts": [], "gap": "", "summary": "", "error": "", "raw": str(text or "")}
    for raw in str(text or "").splitlines():
        line = raw.strip().lstrip("-*· ").strip().replace("｜", "|")
        if not line:
            continue
        if line.startswith("!"):
            body = re.sub(r"^!\s*(?:缺口\s*[：:]\s*)?", "", line[1:].strip())
            if body and not out["gap"]:
                out["gap"] = body.strip()
            continue
        if line.startswith("@"):
            body = re.sub(r"^@\s*(?:总评\s*[：:]\s*)?", "", line[1:].strip())
            if body:
                out["summary"] = body.strip()
            continue
        m = re.match(r"^[Vv]\s*(\d+)\s*[.、:：]?\s*(.*)$", line)
        if not m:
            continue
        for idx in _digest_idx_list(m.group(1)):
            if not _valid_idx(idx, card_count):
                continue
            rest = m.group(2).strip()
            parts = [p.strip() for p in rest.split("|") if p.strip()]
            head = parts[0] if parts else rest
            reason = "｜".join(parts[1:]).strip()
            into = -1
            if "合并" in head:
                verdict = "合并"
                mm = re.search(r"(\d+)", head)
                if mm:
                    into = _safe_int(mm.group(1), 0) - 1
                if into < 0 and len(parts) > 1:
                    mm = re.search(r"(\d+)", parts[1])
                    if mm:
                        into = _safe_int(mm.group(1), 0) - 1
                    reason = "｜".join(parts[2:]).strip()
            elif "否决" in head or "不采纳" in head or "驳回" in head or "拒绝" in head:
                verdict = "否决"
            elif "采纳" in head or "通过" in head:
                verdict = "采纳"
            else:
                continue
            if into >= 0 and not _valid_idx(into, card_count):
                into = -1
            out["verdicts"].append({"idx": idx, "verdict": verdict,
                                    "into": int(into), "reason": reason})
    if not (out["verdicts"] or out["gap"] or out["summary"]):
        out["error"] = "裁判输出无法解析（没有认出任何 V 行）"
    return out


VERDICT_HISTORY_MAX = 20      # 每张卡最多记多少轮结论（防 card_json 无限膨胀）


def _verdict_history(card: dict) -> list:
    """卡片上「历轮裁判结论」的副本（坏数据当空表，永不抛）。"""
    raw = (card or {}).get("_verdict_history")
    if not isinstance(raw, list):
        return []
    return [dict(x) for x in raw if isinstance(x, dict)]


def _remember_verdict(card: dict, *, round_no: int, verdict: str, reason: str,
                      into: int) -> None:
    """把这一轮结论追加进历史；同一轮重复裁定覆盖该轮那一条（不堆积）。"""
    hist = _verdict_history(card)
    rnd = int(round_no or 0)
    if rnd:
        hist = [h for h in hist if _safe_int(h.get("round"), 0) != rnd]
    hist.append({"round": rnd, "verdict": str(verdict or ""),
                 "reason": str(reason or ""), "into": int(into)})
    card["_verdict_history"] = hist[-VERDICT_HISTORY_MAX:]


def apply_verdicts(cards: list[dict], verdicts: dict | list, *,
                   round_no: int = 0) -> dict:
    """把裁判结论贴到卡片上（`_verdict` / `_verdict_reason` / 合并走 `_merged_into`）。

    2026-11-27 三期：
    - `round_no` 记进 `_verdict_round`（**最新一轮为准**），并追加 `_verdict_history`；
    - **没被这一轮点到的卡保留上一次结论**（从历史最后一条恢复）——裁判只写
      「清单里有的编号」，没提到不等于改判，旧轮结论不能凭空消失。
    """
    cards = list(cards or [])
    data = verdicts if isinstance(verdicts, dict) else {"verdicts": verdicts or []}
    for i, card in enumerate(cards):
        for key in ("_verdict", "_verdict_reason", "_merged_into",
                    "_merge_target", "_merge_reason", "_verdict_round"):
            card.pop(key, None)
        # 先把上一轮（或更早）的结论挂回去，这一轮点到的会在下面覆盖
        hist = _verdict_history(card)
        if not hist:
            continue
        last = hist[-1]
        kind = str(last.get("verdict") or "")
        if kind not in CHAT_VERDICTS:
            continue
        card["_verdict"] = kind
        card["_verdict_reason"] = str(last.get("reason") or "")
        card["_verdict_round"] = _safe_int(last.get("round"), 0)
        into = _safe_int(last.get("into"), -1)
        if kind == "合并" and 0 <= into < len(cards) and into != i:
            card["_merged_into"] = into
            card["_merge_target"] = _card_identity(cards[into])
            card["_merge_reason"] = str(last.get("reason") or "")

    counts = {"采纳": 0, "否决": 0, "合并": 0, "ignored": 0}
    for item in data.get("verdicts") or []:
        idx = _safe_int((item or {}).get("idx"), -1)
        if not (0 <= idx < len(cards)):
            counts["ignored"] += 1
            continue
        kind = str((item or {}).get("verdict") or "")
        if kind not in CHAT_VERDICTS:
            counts["ignored"] += 1
            continue
        card = cards[idx]
        reason = str((item or {}).get("reason") or "")
        into = _safe_int((item or {}).get("into"), -1)
        card["_verdict"] = kind
        card["_verdict_reason"] = reason
        card["_verdict_round"] = _safe_int(round_no, 0)
        counts[kind] += 1
        if kind == "合并":
            if 0 <= into < len(cards) and into != idx:
                card["_merged_into"] = into
                card["_merge_target"] = _card_identity(cards[into])
                card["_merge_reason"] = reason
            else:
                card.pop("_merged_into", None)
                card.pop("_merge_target", None)
                counts["合并"] -= 1
                counts["ignored"] += 1
                into = -1
        _remember_verdict(card, round_no=round_no, verdict=kind,
                          reason=reason, into=into)
    counts["verdicts"] = len(data.get("verdicts") or [])
    counts["round"] = _safe_int(round_no, 0)
    return counts


def mark_duplicates(cards: list[dict], prior_cards=None) -> int:
    """重复建议只标 `_duplicate`，**不删卡**（老板明确要求）。

    判据：`sig_exact` 相同，或「标题 + 一句话」相似度 ≥0.85。
    同一条消息内部的重复也要标（后来的那张标，前一张不动）。
    """
    known = list(prior_cards or [])
    marked = 0
    for card in cards or []:
        sig = str(card.get("sig_exact") or "")
        mine = norm_text(f"{card.get('title') or ''}{card.get('one_line') or ''}")
        dup = None
        for prev in known:
            if sig and sig == str(prev.get("sig_exact") or ""):
                dup = prev
                break
            other = norm_text(f"{prev.get('title') or ''}{prev.get('one_line') or ''}")
            if not mine or not other:
                continue
            sm = difflib.SequenceMatcher(None, mine, other)
            if sm.quick_ratio() < 0.8:
                continue
            if sm.ratio() >= 0.85:
                dup = prev
                break
        if dup is not None:
            card["_duplicate"] = 1
            card["_dup_of"] = str(dup.get("title") or "")
            marked += 1
        known.append(card)
    return marked


def jailbreak_overhead_chars(store, profile: dict, *, enabled: bool = True) -> int:
    """这次请求里**不属于提示词本体**的字符开销（破甲全文 + 固定协议）。

    为什么要算：群聊走的是 `run_bare`，报文体 = 提示词 + 整套破甲。旧估算只看
    提示词，破甲「按档案自带」这层完全不进门，几万字的工具会话骨架一发出去就
    顶爆渠道窗口（表现为莫名其妙的 400 / 空响应）。这里按档案的破甲原文长度
    保守估一次（toolloop 档案发的是骨架，layered 发的是各段原文，都落在同一份
    文本里），再加 400 字符给交稿标记 / 工具定义 / 完成标志。
    """
    if not enabled or store is None:
        return 0
    try:
        if not store.get_jailbreak_enabled():
            return 0
        text = store.resolve_jailbreak_text_for_profile(profile or {}) or ""
    except Exception:
        return 0
    return len(text) + 400


def chat_window_status(prompt: str, profile: dict, *, output_reserve: int = 0,
                       overhead_chars: int = 0) -> dict:
    """估算「输入 token / 该档案窗口」。超限时由界面弹三选一，**绝不自动裁剪**。

    `output_reserve` 缺省用档案的 max_tokens（输出长度由档案决定，程序不加限制）。
    `overhead_chars`（2026-11-27）：随请求一起发出的固定开销（破甲全文等），
    计入输入侧。此前不算它，估价普遍偏乐观。
    """
    profile = profile or {}
    try:
        window = int(profile.get("context_length") or DEFAULT_CONTEXT_LENGTH)
    except (TypeError, ValueError):
        window = DEFAULT_CONTEXT_LENGTH
    window = max(1000, window)
    input_tokens = estimate_tokens(prompt or "")
    overhead_tokens = estimate_tokens("字" * max(0, int(overhead_chars or 0)))
    input_tokens += overhead_tokens
    try:
        out = int(output_reserve or profile.get("max_tokens") or 2000)
    except (TypeError, ValueError):
        out = 2000
    out = max(0, out)
    used = input_tokens + out
    ratio = used / window if window else 0.0
    return {
        "ok": used <= window,
        "over": max(0, used - window),
        "window": window,
        "input_tokens": input_tokens,
        "overhead_tokens": overhead_tokens,
        "output_tokens": out,
        "used": used,
        "ratio": round(ratio, 4),
        "note": (f"输入约 {input_tokens} token"
                 + (f"（含破甲等固定开销 {overhead_tokens}）" if overhead_tokens else "")
                 + f" + 输出预留 {out} / 窗口 {window} token（{ratio * 100:.0f}%）"),
        "chars": len(prompt or ""),
    }


# =====================================================================
# 群聊续写（2026-11-28 八期）
# =====================================================================
#
# 老板原话：「点子炉里面模型也应该有续写功能呀，就像其他环节一样，而且最好有一个
# 自动续写的按钮，我点击就可以在检测到中途断开的时候自动续写（和自动模式一样，
# 如果是破限失败那就不是自动续写而是自动重试了）」。
#
# 三种结局分开处置，**顺序就是判据优先级**（拒答稿接着写只会从垃圾后面接）：
#   ① 平台审核 / 上游拦截 → 什么都不做（同报文重发必再被拦，烧钱还掩盖问题）；
#   ② 破限失败（拒答 / 空输出）→ **重试**（同报文 + 强化推杆，与自动模式同权）；
#   ③ 中途断开（stopped / abrupt / length / JSON 没闭合）→ **续写**（把已生成
#      原文当断点，接着写，拼回同一条发言）。
# 判据本身放这里（纯函数），桌面控制器只按 kind 决定动作。
CHAT_CONTINUE_MAX = 3          # 一条发言最多续写几段（自动 + 手动共用同一上限）
CHAT_RETRY_MAX = 2             # 破限失败最多自动重试几次
CHAT_CONTINUE_TAIL = 3000      # 窗口不够时，续写只带前文末尾这么多字
CHAT_CONTINUE_THINK_TAIL = 2000  # 轻量续写带上轮思考时只带末尾这么多字


def chat_turn_issue(text: str, res: dict | None = None,
                    parsed: dict | None = None) -> tuple[str, str]:
    """一条群聊发言的体检：返回 `(kind, 人话原因)`。**永不抛异常**。

    kind 取值（界面/控制器按它决定动作）：
    - `""`        合格，正常落库；
    - `"broken"`  中途断开 → 可以续写（把已生成原文当断点接着写）；
    - `"refusal"` 破限失败（拒答 / 空输出）→ 应该重试（同报文 + 强化推杆）；
    - `"safety"`  平台审核 / 上游拦截 → 续写和重试都别做。

    为什么拒答要排在断连前面：拒答稿本身是垃圾，从它后面「接着写」等于把垃圾
    留进正文；而 finish_reason=length 也常常同时出现在短拒答上。先判拒答，
    才不会被「长度」这个技术形态骗过去。
    """
    res = res or {}
    parsed = parsed or {}
    raw = str(text or "")
    # ① 审核 / 上游拦截：请求已到达渠道或模型，但内容被挡下——重发必再被挡
    if bool(res.get("safety_blocked")) or str(res.get("finish_reason") or "") == "sensitive":
        return "safety", ("被平台内容审核在生成中途掐断"
                          f"（finish_reason={res.get('finish_reason') or 'content_filter'}）："
                          "同报文重试必然再被掐")
    if bool(res.get("upstream_blocked")) or bool(res.get("model_safety_refusal")):
        return "safety", "上游拦截（返回的是拦截说明而不是发言）：同报文重试无效"
    # ② 空输出 / 拒答：可重试（带强化推杆），不可续写
    if not raw.strip():
        return "refusal", "这一条没有返回任何内容"
    try:
        from .pipeline import detect_refusal, detect_blocked_output, detect_silent_refusal
        if (detect_refusal(raw) or detect_blocked_output(raw)
                or detect_silent_refusal(raw)):
            return "refusal", "模型拒答（不是格式问题）：可带强化推杆重试"
    except Exception:
        pass
    # ③ 中途断开：可续写
    stopped = str(res.get("status") or "") == "stopped" or bool(res.get("abrupt"))
    truncated = (bool(res.get("truncated"))
                 or str(res.get("finish_reason") or "") == "length")
    json_open = bool(parsed.get("has_json")) and not bool(parsed.get("json_ok"))
    if stopped:
        return "broken", "连接被掐断（发言没写完）"
    if truncated:
        return "broken", "输出到达上限被截断（发言没写完）"
    if json_open:
        return "broken", "建议卡 JSON 没闭合（卡片写到一半被截断）"
    return "", ""


def chat_message_unfinished(meta: dict | None) -> bool:
    """一条**已落库**的发言是否「没写完」——气泡据此亮「续写」按钮。

    为什么不能只看 `meta["broken"]`（2026-11-28 八期 a2，老板实测）：

    1. **审核掐断同样留下半截东西**。`safety` 的处置是「不自动续写、不自动重试」，
       但正文可能正好断在半句、卡片 JSON 可能断在数组中间；老板要能**手动**救一次
       （续写报文是「前文尾巴 + 续写指令」，与被掐的原报文不同，有机会过）。
    2. **旧消息没有 `broken` 键**。八期之前的发言只写了 `truncated`，库里躺着的
       半截稿点了「续写」却找不到按钮。
    3. **`refusal` / 空稿不给**：拒答稿从后面接只会越接越歪，该走「从这条重跑」。

    参数只认 `meta_json`（已落库那份），不读正文——正文为空的判定由界面另做
    （空气泡一定挂红条，不该再给一颗让人误点的「续写」）。
    """
    m = meta or {}
    if bool(m.get("broken")) or bool(m.get("truncated")):
        return True
    if bool(m.get("has_json")) and not bool(m.get("json_ok")):
        return True
    # 这些 issue 都意味着「上一次没写完」：safety 断在半句、window 被窗口挡住、
    # channel 续写时调用失败、broken 到上限还没写完。refusal / 空稿不在此列。
    return str(m.get("issue_kind") or "") in ("safety", "broken", "window", "channel")


def chat_continue_issue(new_text: str) -> str:
    """续写**新增段**的体检：返回 '' = 合格，否则一句人话原因。

    只看这一轮新写出来的那段（与自动模式同一套道理：合并稿永远「够长」，
    拿合并稿过闸等于不设闸）。判据保守——只有「什么都没写」和「写的是拒答」
    才丢，其余一律接受（宁可多接一段，也不把正常续写误杀）。
    """
    s = str(new_text or "").strip()
    if not s:
        return "续写没有返回任何新内容"
    try:
        from .pipeline import detect_refusal, detect_blocked_output
        if detect_refusal(s) or detect_blocked_output(s):
            return "续写段出现拒答腔"
    except Exception:
        pass
    return ""


# 群聊续写的专用说明（拼在任务指令里）：普通 `build_continue_task` 只说「接着写」，
# 但群聊的一多半断点落在**建议卡 JSON 数组中间**——模型不知道要补 `]`，常见反应是
# 重新开头再输出一遍整份 JSON（拼接后两张卡重复）。这段话就是为了堵这个。
CHAT_CONTINUE_NOTE = (
    "【本次是群聊发言的续写】你上一次的发言在中途被掐断了，下面是已经写出来的部分。"
    "请**从断开的地方接着写**，不是重新发一次言：\n"
    "- 断在建议卡 JSON 数组中间：直接接着补完剩下的卡，最后补上结尾的 `]`；"
    "**不要重新输出已经写过的卡，不要从头再开一个 `[`**；\n"
    "- 断在正文（发言 / 新坑 / 评析）中间：接着那句话往下写，不要重复已写过的段落；\n"
    "- 保持原来的分段与标记（【发言】/【新坑】/【评析】/【建议】+ JSON 数组），"
    "不要加开场白、不要总结前面写了什么、不要道歉。"
)


def build_chat_continue_task(store, *, task: str = "", base: str = "",
                             thinking: str = "", role: str = "member",
                             tail_chars: int = 0, light: bool = False) -> str:
    """组装群聊续写的任务指令。

    - `task`：这条发言**原来那份任务指令**（有就带上：底稿/坑板/前面发言都在里面，
      模型看得见它当时要干什么，续写才接得上）；日志被清理时传空串；
    - `base`：已生成原文（断点）；`tail_chars>0` 时只带末尾这么多字
      （窗口不够时的降级，前文全文塞不进去）；
    - `light=True`：**轻量续写**——不带原任务（它可能几万字），只带续写说明 +
      输出格式协议 + 前文尾巴。这是「原任务 + 全文」超窗时的兜底，保证一定能发出去；
    - `thinking`：上一轮的思考（reasoning_content）。调用方要据此给
      `run_bare(continue_round=True)` 才算「照结论写」。
    """
    from .pipeline import build_continue_task
    base_text = str(base or "")
    tail = max(0, int(tail_chars or 0))
    if tail and len(base_text) > tail:
        base_text = base_text[-tail:]
    think_text = str(thinking or "")
    if light and len(think_text) > CHAT_CONTINUE_THINK_TAIL:
        # 轻量模式连思考也只带结论的尾巴：它可能几万字，本身就是超窗元凶
        think_text = think_text[-CHAT_CONTINUE_THINK_TAIL:]
    if light:
        is_judge = str(role or "") == "judge"
        key = "synopsis_chat_format_judge" if is_judge else "synopsis_chat_format_member"
        try:
            proto = _channel_text(
                store, key, need=("@ 总评", "V ") if is_judge else ("【发言】", "【建议】"))
        except Exception:
            # 没有 store（纯逻辑测试 / 未打开项目）时回落到内置协议原文：
            # 续写宁可带一份默认协议，也不能让模型自由发挥格式。
            from . import task_templates as _tt
            proto = str(_tt.TEMPLATES.get(key) or "")
        head = ("【续写任务】上一次群聊发言在中途被掐断。为了不超出窗口，这里只带它的"
                "**结尾部分**（前面已经写好的内容会原样保留，不需要你重写）。\n"
                "请从断点处接着写下去：不要重新开头、不要重复、不要总结。")
        task_text = head + "\n\n" + (proto or "") + "\n\n" + CHAT_CONTINUE_NOTE
    else:
        task_text = (str(task or "").strip() + "\n\n" + CHAT_CONTINUE_NOTE).strip()
    return build_continue_task(task_text, base_text, think_text)


def plan_chat_continue(store, profile: dict, *, task: str = "", base: str = "",
                       thinking: str = "", role: str = "member",
                       jailbreak_on: bool = True) -> dict:
    """决定这次续写**发什么**：先试「原任务 + 前文全文」，超窗再退到轻量/尾巴。

    返回 `{ok, mode, prompt, tail, status, error}`：
    - `mode="full"`  原任务 + 前文全文；
    - `mode="light"` 轻量指令 + 前文末尾 `tail` 字（窗口不够时的降级）。
    `status` 是 `chat_window_status` 的原始结果，界面/控制器据此说明「为什么降级」。

    红线：**绝不因为超窗就放弃续写**——降级到轻量还超，才返回 ok=False（并说清
    是「续写任务本身超窗」，让老板换窗口更大的档案），而不是悄悄发一个必 400 的请求。
    """
    base_text = str(base or "")
    think_text = str(thinking or "")
    overhead = jailbreak_overhead_chars(store, profile or {},
                                        enabled=bool(jailbreak_on))

    def _status(prompt: str) -> dict:
        return chat_window_status(prompt, profile or {}, output_reserve=0,
                                  overhead_chars=overhead)

    full = build_chat_continue_task(store, task=task, base=base_text,
                                    thinking=think_text, role=role)
    st = _status(full)
    if st.get("ok"):
        return {"ok": True, "mode": "full", "prompt": full, "tail": 0, "status": st,
                "error": ""}
    for tail in (CHAT_CONTINUE_TAIL, 1600, 900):
        if len(base_text) <= tail:
            continue          # 尾巴比前文还长，裁了等于没裁 → 换更小的档
        light = build_chat_continue_task(store, base=base_text, thinking=think_text,
                                         role=role, tail_chars=tail, light=True)
        st2 = _status(light)
        if st2.get("ok"):
            return {"ok": True, "mode": "light", "prompt": light, "tail": tail,
                    "status": st2, "error": ""}
    return {"ok": False, "mode": "", "prompt": "", "tail": 0, "status": st,
            "error": ("续写任务本身超出该档案窗口（前文太长）：换一个窗口更大的"
                      "档案，或把这条重跑短一点")}


def chat_cost(cost_json) -> dict:
    """消息花费归一：{"元": 0.02}。坏 JSON 返回空表。"""
    if isinstance(cost_json, dict):
        data = cost_json
    else:
        try:
            data = json.loads(cost_json or "{}")
        except (TypeError, ValueError):
            return {}
    out: dict[str, float] = {}
    if not isinstance(data, dict):
        return out
    for k, v in data.items():
        try:
            out[str(k)] = round(float(v), 4)
        except (TypeError, ValueError):
            continue
    return out


def merge_chat_cost(total: dict, add: dict) -> dict:
    """两份花费按币种相加（不同币种绝不混算）。"""
    out = {str(k): float(v) for k, v in (total or {}).items()}
    for k, v in (add or {}).items():
        out[str(k)] = round(out.get(str(k), 0.0) + float(v), 4)
    return out


def chat_tokens(msg) -> dict:
    """一条消息的 token 明细：`{"in", "out", "total", "detail"}`。

    `tokens` 列存的是 in+out 合计；in/out 分项在 `meta_json["tokens_in"/"tokens_out"]`
    （2026-11-27 二期 B 起写）。旧消息只有合计 → `detail=False`，界面别硬拆。
    """
    msg = msg or {}
    meta = _msg_meta(msg)
    total = _safe_int(msg.get("tokens"), 0)
    tin = _safe_int(meta.get("tokens_in"), 0)
    tout = _safe_int(meta.get("tokens_out"), 0)
    detail = bool(tin or tout)
    if not total:
        total = tin + tout
    return {"in": tin, "out": tout, "total": total, "detail": detail}


# 卡片筛选的四组条件（2026-11-27 二期 B）：**只影响显示，不删卡、不改勾选**。
CARD_FILTER_KINDS = ("深挖", "修补", "加线")
CARD_FILTER_VERDICTS = ("采纳", "否决", "合并", "未裁")
# 「已归档」= 所属那一轮已经吸收进总纲（2026-11-28 七期）。默认不显示，
# 因为它已经写进底稿了，继续摆在「本轮建议」里会让老板以为还要再吸收一次。
CARD_FILTER_MARKS = ("疑似加线", "重复", "已撤回", "已归档")


def filter_cards(cards, *, pit: str = "", kind: str = "", verdict: str = "",
                 mark: str = "") -> list[dict]:
    """按「坑 / 类型 / 裁判 / 标记」筛卡。空串 = 全部。

    三条口径（老板 2026-11-27 定、2026-11-28 扩）：
    - `mark=""`（全部）**既不含已撤回、也不含已归档**，要看它们就选对应的标记——
      撤回过的、已经吸收进总纲的卡默认就该消失在视线里，但一条都没删。
    - 「未裁」= 没有 `_verdict` 的卡；`kind` 为空的卡算「未标」。
    - 已撤回优先于已归档：撤回的卡即使轮次被归档，仍只出现在「已撤回」里。
    """
    out: list[dict] = []
    want = {"已撤回": "superseded", "已归档": "archived"}.get(str(mark or ""), "")
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        sup = is_superseded_card(card)
        arch = is_archived_card(card) and not sup
        if want == "superseded":
            if not sup:
                continue
        elif want == "archived":
            if not arch:
                continue
        elif sup or arch:
            continue
        if pit:
            if pit_of(card.get("pit")) != str(pit):
                continue
        if kind:
            got = kind_of(card.get("kind"))
            if str(kind) == "未标":
                if got:
                    continue
            elif got != str(kind):
                continue
        if verdict:
            got = str(card.get("_verdict") or "")
            if str(verdict) == "未裁":
                if got:
                    continue
            elif got != str(verdict):
                continue
        if mark and not want:
            if mark == "疑似加线":
                if not card.get("_addline"):
                    continue
            elif mark == "重复":
                if not card.get("_duplicate"):
                    continue
        out.append(card)
    return out




# 每类坑的写法指令（2026-11-26）：吸收时贴在每组前面，模型照着写就不用猜。
PIT_WRITING_HINTS = {
    "薄": ("把选中的填法按递进（第一次到最后一次）展开写进这一段；至少 3 步；"
           "每步写清手段与后果；不改这一段之外的文字。"),
    "理": "按选中的修法改掉；写明改了哪一句；改完为什么就站得住。",
    "平": "可以在现有结构内加一条巧线；必须用现有人物；必须在这一段结尾收束回主线。",
    "用户指定": "按作者指定的方向写具体；只用底稿里已有的人物、地点、物件。",
}
_UNPITTED_HINT = ("按「深挖优先」处理：把底稿里对应的那一句写具体；"
                  "不得新增有名有姓的角色，不要另起支线。")
_OFF_PIT_HINT = ("接入已有情节，用现有人物收束，不另起支线；"
                 "不得新增有名有姓的角色。")

# 吸收写法也是模板（`synopsis_idea_absorb_hints`，2026-11-27 起老板可改）：
# 程序按这六个方括号小节拆开，分别贴到对应分组前面。缺哪节回落内置默认。
# 小节标题新旧词都认（「你指定」是 2026-11-29 前的旧写法，归一到「用户指定」）。
ABSORB_HINT_KINDS = ("薄", "理", "平", "用户指定", "未分坑", "坑外")
_ABSORB_HINT_HEAD_RE = re.compile(
    r"^\s*【(薄|理|平|用户指定|你指定|未分坑|坑外)】\s*(.*)$")


def parse_absorb_hints(text: str) -> dict:
    """把吸收写法按【薄】【理】【平】【用户指定】【未分坑】【坑外】拆成字典。

    小节可以跨多行；认不出的行归到当前小节；没有小节标题的行直接丢掉。
    缺的节**不出现在结果里**（调用方各自回落内置默认），绝不抛异常。
    旧词「你指定」标题归一到「用户指定」（老板自定义模板里存着旧词）。
    """
    out: dict[str, list[str]] = {}
    cur = ""
    for line in str(text or "").splitlines():
        m = _ABSORB_HINT_HEAD_RE.match(line)
        if m:
            cur = ("用户指定" if m.group(1) in ("你指定", "用户指定")
                   else m.group(1))
            out.setdefault(cur, [])
            rest = m.group(2).strip()
            if rest:
                out[cur].append(rest)
            continue
        if cur and line.strip():
            out[cur].append(line.strip())
    return {k: "\n".join(v).strip() for k, v in out.items() if v}


def absorb_hints(store=None) -> dict:
    """按坑写法：模板优先、逐节回落内置（六节各取各的）。

    `store=None` 时只用内置默认（单元测试/纯逻辑调用用）。
    """
    base = dict(PIT_WRITING_HINTS)
    base["未分坑"] = _UNPITTED_HINT
    base["坑外"] = _OFF_PIT_HINT
    if store is None:
        return base
    from . import task_templates as tt
    got = parse_absorb_hints(tt.render("synopsis_idea_absorb_hints", store))
    out = dict(base)
    out.update({k: v for k, v in got.items() if v})
    return out


def render_feedback(cards: list[dict], device: str = "", base: str = "",
                    spots=None, judge_note: str = "", store=None) -> str:
    """把选中的点子渲染成 `synopsis_iter` 的 feedback。

    2026-11-26 起**按坑分组**（设计文档 §5.4.1）：每组前面写清这一类坑该怎么写，
    薄处坑要求至少 3 步递进。坑外的卡（pit=0）与未分坑的旧卡各成一组，各有写法。
    `spots` 缺省时退回旧行为（按落点分组）——老批次、老测试不受影响。

    `store`（2026-11-27）：传了就按老板改过的「按坑写法」模板
    （`synopsis_idea_absorb_hints`）渲染，缺节逐节回落内置；不传用内置默认。

    落点为空时把「所有已有段落」都算可动范围——否则模型会以为哪儿都不许碰。

    `judge_note`（2026-11-27 二期 B）：老板**编辑过**的裁判汇总，原样贴在卡片之前。
    它是最硬的方向指令（哪条采纳、哪条否决、哪个坑还缺），所以放在最前面；
    空串 = 不注入（一期路径与「没请裁判」的批次行为完全不变）。

    规则 4（2026-11-29 老板改口径）：不再写死「不得新增分卷」——卷数听老板的：
    插话明确要求加卷/拆卷就照办（新卷号连续顺延），老板没提卷数就保持原卷数。
    程序侧 `check_base_intact` 同步放开「新增卷」（丢卷/清空/缩水照旧拦）。
    """
    cards = [c for c in (cards or []) if c and not is_superseded_card(c)]
    hints = absorb_hints(store)
    if not cards:
        return ""
    spots_data = normalize_spots(spots) if spots else {"core": "", "keep": "", "pits": []}
    pit_map = {str(p.get("id") or ""): p for p in spots_data["pits"]}
    hints_level = {
        "总纲": "（总纲级：改设定/规则/结构，写进整体层或对应分卷的设定段）",
        "情节": "（情节级：写进对应分卷的事件线，说清前因后果与代价）",
        "素材": "（素材级：登记为该段的可用素材或可写看点即可，不必写进主线事件）",
    }

    def card_block(n: int, card: dict, pit: dict | None) -> str:
        level = str(card.get("level") or "总纲")
        rel = card.get("relation") or ""
        scope = str(card.get("scope") or (pit or {}).get("scope") or "").strip()
        lines = [f"{n}. {card.get('title') or ''}"
                 + (f"（落点：{scope}）" if scope else ""), f"   层级：{level}"
                 + (f" · {rel}" if rel else "")]
        if card.get("dir"):
            lines.append(f"   方向：{card['dir']}")
        if card.get("kind"):
            lines.append(f"   填法类型：{card['kind']}")
        if card.get("gain"):
            lines.append(f"   效果：{card['gain']}")
        # 「一句话」不再发给总纲修改员（2026-11-29 老板定调）：它要么是正文首句
        # （normalize_card 缺省用它补），要么是正文的压缩复述，与「内容」必然重复。
        if card.get("why"):
            lines.append(f"   为什么好玩：{card['why']}")
        body = str(card.get("body") or "").strip()
        mech = str(card.get("mechanism") or "").strip()
        if body and (body != mech or not card.get("change")):
            lines.append(f"   内容：{body}")
        else:
            if card.get("change"):
                lines.append(f"   改了底稿什么：{card['change']}")
            if mech:
                lines.append(f"   怎么落地：{mech}")
        if card.get("cost"):
            lines.append(f"   代价：{card['cost']}")
        lines.append("   " + hints_level.get(level, hints_level["总纲"]))
        return "\n".join(lines)

    blocks: list[str] = []
    n = 0
    touched_scopes: set[str] = set()
    free = False
    if pit_map:
        # --- 按坑分组（新路）---
        buckets: dict[str, list[dict]] = {}
        for card in cards:
            pid = pit_of(card.get("pit"))
            key = pid if (pid and pid in pit_map) else ("0" if pid == "0" else "?")
            buckets.setdefault(key, []).append(card)
        keys = [k for k in sorted(
            (k for k in buckets if k.startswith("P")),
            key=lambda s: cn_to_int(s.lstrip("Pp")))]
        if "0" in buckets:
            keys.append("0")
        if "?" in buckets:
            keys.append("?")
        for key in keys:
            members = buckets.get(key) or []
            pit = pit_map.get(key) or {}
            off = key == "0"
            unknown = key == "?"
            if off:
                head = f"【坑外点子（pit=0）】共 {len(members)} 条"
                hint = hints.get("坑外") or _OFF_PIT_HINT
            elif unknown:
                head = f"【未分坑（坑号对不上已勾选的坑）】共 {len(members)} 条"
                hint = hints.get("未分坑") or _UNPITTED_HINT
            else:
                head = (f"【{pit.get('id')} {pit.get('kind')} · {pit.get('title')}"
                        f"】共 {len(members)} 条")
                hint = (hints.get(str(pit.get("kind") or ""))
                        or hints.get("未分坑") or _UNPITTED_HINT)
            lines = [head]
            if pit.get("anchor"):
                lines.append(f"底稿原句：{pit['anchor']}")
            if pit.get("lack"):
                label = "哪里站不住" if pit.get("kind") == "理" else "现在缺什么"
                lines.append(f"{label}：{pit['lack']}")
            if pit.get("effect"):
                lines.append(f"读者会失去什么：{pit['effect']}")
            lines.append(f"写法：{hint}")
            for card in members:
                n += 1
                lines.append("")
                lines.append(card_block(n, card, pit))
            scope = str(pit.get("scope") or "").strip()
            if scope and scope != "由你判断":
                touched_scopes.add(scope)
            if not scope or scope == "由你判断" or any(
                    not str(c.get("scope") or "").strip() for c in members):
                free = True
            blocks.append("\n".join(lines))
        # 坑里勾了但一张卡都没选：也要告诉模型这个坑没填（不然它会自己补一个）
        missing = [p for pid, p in pit_map.items()
                   if p.get("checked") and pid not in buckets]
        if missing:
            names = "、".join(f"{p.get('id')} {p.get('title')}" for p in missing)
            blocks.append(f"【这波没选填法的坑（本次不要动）：{names}】")
    else:
        # --- 旧路：按落点分组（兼容没有坑的老批次）---
        order: list[str] = []
        grouped: dict[str, list[dict]] = {}
        for card in cards:
            scope = str(card.get("scope") or "").strip() or "落点由你判断"
            if scope not in grouped:
                grouped[scope] = []
                order.append(scope)
            grouped[scope].append(card)
        order.sort(key=lambda s: (0 if s == "整体层" else (2 if s == "落点由你判断" else 1),
                                  scope_index(s)))
        for scope in order:
            members = grouped[scope]
            if scope and scope != "落点由你判断":
                touched_scopes.add(scope)
            else:
                free = True
            lines = [f"【{scope}】共 {len(members)} 条"]
            for card in members:
                n += 1
                lines.append("")
                lines.append(card_block(n, card, None))
            blocks.append("\n".join(lines))

    untouched: list[str] = []
    if base:
        pb = parse_base(base)
        names = ["整体层"] if (pb.get("overview") or "").strip() else []
        names += [f"分卷{int(v.get('index') or 0)}" for v in (pb.get("volumes") or [])]
        touched = {"整体层"} | touched_scopes
        if free:
            touched |= set(names)
        untouched = [nm for nm in names if nm not in touched]

    rules = ["1. 这是增量修改，不是重写：只改上面点到的段落，其余段落一个字都不要动。"]
    if untouched:
        rules.append("   其余（原样保留）：" + "、".join(untouched) + "。")
    if device:
        rules.append(f"2. 中央装置只有一套：「{device}」。不得引入第二套体系、第二层世界规则。")
    else:
        rules.append("2. 中央装置只有一套。不得引入第二套体系、第二层世界规则。")
    rules.append("3. 不得出现章节级细节（第几章、对白、分镜）。")
    rules.append("4. 卷数听老板的：老板插话明确要求加卷/扩卷/拆卷时，按老板要求"
                 "增删分卷（新卷号从现有末卷连续顺延）；老板没提卷数时保持原有卷数"
                 "（## 整体层 / ### 分卷N：卷名），不擅自增删分卷。")
    rules.append("5. 薄处坑必须写成至少 3 步递进（每步有时间或手段上的推进），"
                 "不许一句「受刑更惨烈」带过。")
    rules.append("6. 不得新增有名有姓的角色；不得另起支线。")
    note_block = ""
    note_text = str(judge_note or "").strip()
    if note_text:
        # 老板编辑过的裁判汇总：放在卡片之前，当作最硬的方向指令
        note_block = "【裁判汇总（老板已编辑）】\n" + note_text + "\n\n"
    return ("请把下面 " + str(n) + " 个填法吸收进总纲。这是增量修改，不是重写。\n\n"
            + note_block
            + "【必须遵守】\n" + "\n".join(rules) + "\n\n" + "\n\n".join(blocks))


# =====================================================================
# 逐坑验收（2026-11-26）：吸收结果回来后按坑机械核对三件事
# =====================================================================

def count_steps(text: str) -> int:
    """数一段里有多少「步」。

    口径（设计文档 §5.4.2「分号或序号都算」）：
    - 有分号 → 分号数 + 1（「第一天…；第二天…；第三天…」= 3 步）；
    - 否则数圈号 / 括号序号 / 行首序号 / 「第N天·第N次·第N轮·第N步」；
    - 都没有才退回句号数（粗算，宁可漏报不要误报成「填上了」）。
    """
    s = str(text or "")
    semi = s.count("；") + s.count(";")
    if semi:
        return semi + 1
    marks = len(re.findall(r"[①②③④⑤⑥⑦⑧⑨⑩]|（[1-9１-９]）|\([1-9]\)", s))
    ordinal = len(re.findall(r"(?:^|[。，、\s])[1-9１-９][.、)）]", s))
    staged = len(re.findall(r"第[一二三四五六七八九1-9][天日次轮步回]", s))
    best = max(marks, ordinal, staged)
    if best:
        return best
    return s.count("。")


def _grams(text: str, n: int = 2) -> set[str]:
    s = norm_text(text)
    if len(s) < n:
        return set()
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def keyword_hit(cards, section_text: str, *, probe=None) -> bool:
    """所选填法的关键词是否出现在这一段里（二元组覆盖率，不需要分词）。

    - 标题覆盖率 ≥ 0.5 算命中（标题短，措辞差一点就算换了说法）；
    - 正文覆盖率 ≥ 0.15 算命中（正文长，能重合这么多说明确实用了这条）；
    - 这一段为空 → 不命中。

    `probe`（2026-11-28）：预切好的二元组集合，同一行被多个坑重复核对时
    省得反复 `_grams`（`verify_pits` 里新增段落列表对每个坑都要扫一遍）。
    """
    probe = probe if probe is not None else _grams(section_text)
    if not probe:
        return False
    for card in cards or []:
        title = _grams(str(card.get("title") or ""))
        if title and len(title & probe) / len(title) >= 0.5:
            return True
        body = _grams(str(card.get("body") or ""))
        if body and len(body & probe) / len(body) >= 0.15:
            return True
    return False


def _para_at(text: str, anchor: str) -> str:
    """取 anchor 所在的那一段（上下扩展到空行/标题为止）。anchor 不在 → 空串。"""
    tgt = norm_text(anchor)
    if not tgt:
        return ""
    lines = str(text or "").splitlines()
    for i, ln in enumerate(lines):
        if tgt in norm_text(ln):
            start = i
            while (start > 0 and lines[start - 1].strip()
                   and not lines[start - 1].lstrip().startswith("#")):
                start -= 1
            end = i
            while (end + 1 < len(lines) and lines[end + 1].strip()
                   and not lines[end + 1].lstrip().startswith("#")):
                end += 1
            return "\n".join(lines[start:end + 1])
    return ""


def _scope_text(text: str, scope: str) -> str:
    """按落点取整块文本（整体层 / 分卷N）；取不到就返回全文。"""
    try:
        pb = parse_base(text)
    except Exception:
        return str(text or "")
    name = str(scope or "").strip()
    if name == "整体层":
        return str(pb.get("overview") or "") or str(text or "")
    idx = scope_index(name)
    if idx > 0:
        for v in pb.get("volumes") or []:
            if int(v.get("index") or 0) == idx:
                return str(v.get("content") or "") or str(text or "")
    return str(text or "")


def _added_paras(base: str, new: str) -> list[str]:
    """新稿里「新增或改写」的行（norm_text 后底稿里没有的），按行返回原文。

    2026-11-28 老板定调：点子允许不改原段、直接写成新段落，逐坑验收不能把
    「找到对应段落」当前提——先在这些新增内容里找填法关键词，写进去了就算填上。
    总纲一段通常就是一行，按行切分即可；没动的行 norm 后与底稿相同，自动排除。
    """
    old_set = {t for t in (norm_text(ln) for ln in str(base or "").splitlines()) if t}
    out = []
    for ln in str(new or "").splitlines():
        t = norm_text(ln)
        if t and t not in old_set:
            out.append(ln)
    return out


def verify_pits(pits, cards, base: str, new: str) -> list[dict]:
    """逐坑验收：吸收稿里「这个坑到底填上了没有」。

    判定顺序（三层递进，2026-11-29 放宽；原三件事见设计文档 §5.4.2）：
    ① 先在「新增/改写段落」（`_added_paras`）里找所选填法的关键词——点子允许
      直接写成新段落，写进去了就算填上，不再要求「找到对应段落并扩写」；
      薄处坑对实际命中关键词的那段数步骤，≥3 步递进的质量闸保留；
    ② 新增段落里没有，再查锚句段落：是否变长 / 关键词是否出现 / 薄处 ≥3 步；
    ③ 锚句段落在新稿里对不上号 → 退化为「落点整块」比较：整卷里关键词出现
      就算填上（2026-11-29 老板口径「允许直接重写总纲」）。触发退化不再要求
      「底稿里找得到锚句」——坑板记的是建坑时的总纲原句，总纲迭代过就过期
      （2026-11-29 老板实测误报一片）；手填坑（「想挖什么」，没有底稿原句）
      也走整卷兜底。整卷没法数步骤，薄处步数闸只在 ①② 有效。

    返回 `[{"id","title","kind","ok","reasons":[...]}]`；**只核对真的选了填法的坑**
    （没选填法的坑本来就没打算动，不参与验收）。一期只标红、不自动重写。
    **已撤回的卡不参与验收**（2026-11-27 二期 B）：它不该被吸收，更不该被判「填上了」。
    """
    pits = [p for p in (pits or []) if p]
    cards = [c for c in (cards or []) if c and not is_superseded_card(c)]
    if not pits or not cards:
        return []
    by_pit: dict[str, list[dict]] = {}
    for card in cards:
        pid = pit_of(card.get("pit"))
        if pid and pid != "0":
            by_pit.setdefault(pid, []).append(card)
    out: list[dict] = []
    added = [(ln, _grams(ln)) for ln in _added_paras(base, new)]
    for pit in pits:
        pid = str(pit.get("id") or "")
        mine = by_pit.get(pid) or []
        if not mine:
            continue
        reasons: list[str] = []
        thin = str(pit.get("kind") or "") == "薄"
        hit = [(ln, g) for ln, g in added if keyword_hit(mine, ln, probe=g)]
        if hit:
            # 填法内容写进新稿了（新段落或扩写段都算；2026-11-28 老板定调）
            if thin:
                steps = max(count_steps(ln) for ln, _g in hit)
                if steps < 3:
                    reasons.append(f"薄处坑不足 3 步递进（数到 {steps} 处）")
            out.append({"id": pid, "title": str(pit.get("title") or ""),
                        "kind": str(pit.get("kind") or ""),
                        "ok": not reasons, "reasons": reasons})
            continue
        anchor = str(pit.get("anchor") or "").strip()
        old_sec = _para_at(base, anchor) if anchor else ""
        new_sec = _para_at(new, anchor) if anchor else ""
        whole = False
        if not new_sec:
            # 锚句在新稿里对不上号：退化为「落点整块」比较（不一定是错）。
            # 2026-11-29 放宽（老板口径「允许直接重写总纲」）：不再要求「底稿里
            # 找得到锚句」才退化——坑板记的是建坑时的总纲原句，总纲迭代过就
            # 过期，过期锚句直接判死是误报；手填坑（没有锚句）也走整卷兜底。
            old_sec = _scope_text(base, str(pit.get("scope") or ""))
            new_sec = _scope_text(new, str(pit.get("scope") or ""))
            whole = True
        if not new_sec:
            reasons.append("所选填法的关键词没出现在新总纲里"
                           + ("，锚句所在的段落也没找到" if anchor else ""))
        else:
            if not whole and len(new_sec) <= len(old_sec) + 4:
                reasons.append(f"这一段没有变长（{len(old_sec)} → {len(new_sec)} 字）")
            if not keyword_hit(mine, new_sec):
                reasons.append("所选填法的关键词没出现")
            if str(pit.get("kind") or "") == "薄" and not whole:
                steps = count_steps(new_sec)
                if steps < 3:
                    reasons.append(f"薄处坑不足 3 步递进（数到 {steps} 处）")
        out.append({"id": pid, "title": str(pit.get("title") or ""),
                    "kind": str(pit.get("kind") or ""),
                    "ok": not reasons, "reasons": reasons})
    return out


def render_absorb_task(store, current: str, feedback: str) -> str:
    """吸收任务指令 = 现有的 `synopsis_iter` 单方案化（**不新增模板**）。

    **一律走 `task_templates.render_synopsis_iter_task`**：总纲页、手机总纲页、
    点子吸收三处共用同一个出口，禁止各自拼 heading / 单方案约束——历史上
    模板写「# 方案一」、单方案约束写「# 方案一：方案标题」，两边一对不上，
    解析端就认不出方案标题，书名叫法也跟着乱（2026-11-25 统一）。
    """
    from .task_templates import render_synopsis_iter_task, synopsis_current
    title = (store.title if store is not None else "") or ""
    return render_synopsis_iter_task(store, 1, current=synopsis_current(title, current),
                                     feedback=feedback or "")


# =====================================================================
# 重写结果判定（三道闸）
# =====================================================================

def compose_rewrite(base: str, ai_text: str) -> dict:
    """把模型输出合进底稿。返回 {"ok":bool,"text":..,"note":..,"mode":..}。

    两条路（与总纲页同口径）：
    - 有【迭代评估】+【修订内容】→ `apply_synopsis_iter_patch` 按段落增量替换
      （未提及的卷逐字不动）；
    - 没协议但**像完整总纲**（整体层有内容且分卷数不少于底稿）→ 整份当全文；
    - 都不是 → **拒绝**。宁可让老板重试，也不能把总纲写残（2026-11-09 真实事故：
      片段被当全文落库，未改的卷全丢）。
    """
    base = (base or "").strip()
    text = (ai_text or "").strip()
    if not text:
        return {"ok": False, "text": "", "note": "模型输出为空", "mode": "reject"}
    try:
        from .iter_review import apply_synopsis_iter_patch, looks_like_full_synopsis, parse_iter_review
    except Exception as e:      # pragma: no cover - 极端环境
        return {"ok": False, "text": "", "note": f"合并模块不可用：{e}", "mode": "reject"}
    parsed = parse_iter_review(text)
    if parsed:
        new, note = apply_synopsis_iter_patch(base, parsed)
        if new is not None:
            return {"ok": True, "text": new, "note": note, "mode": "patch"}
        return {"ok": False, "text": "", "note": note, "mode": "reject"}
    if looks_like_full_synopsis(text, base):
        return {"ok": True, "text": text, "note": "模型整份重写（未按两段式协议）",
                "mode": "full"}
    return {"ok": False, "text": "",
            "note": "模型没按两段式【迭代评估】【修订内容】输出，也不是完整总纲",
            "mode": "reject"}


@lru_cache(maxsize=6)
def _parse_base_cached(base: str) -> dict:
    """`parse_base` 的缓存层：同一段总纲反复解析很贵（12k 字约 30ms）。

    底稿在一次刷新里要被解析好几次（左栏卷名、报账、三道闸、差异比对），
    原来每次都重新跑一遍 `Pipeline.parse_synopsis_volumes`，切回本页就有一次
    30~50ms 的顿感（2026-11-25 老板反馈「这个界面怎么这么卡」）。
    缓存的结果**只读**：`parse_base` 返回副本，调用方随便改都不会污染缓存。
    """
    try:
        from .pipeline import Pipeline
        return Pipeline.parse_synopsis_volumes(base or "")
    except Exception:
        return {"overview": (base or "").strip(), "volumes": []}


def parse_base(base: str) -> dict:
    """解析底稿 → {overview, volumes:[{index,title,content}]}。解析器不可用时安全返回。

    返回**深一层的副本**（卷字典也是新的）：缓存里存的那份是只读母本，
    页面/闸门就地改字段（例如给卷补 scope）不会串到下一次解析。
    """
    got = _parse_base_cached(base or "")
    return {"overview": got.get("overview") or "",
            "volumes": [dict(v) for v in (got.get("volumes") or [])]}


def base_indexes(base: str) -> set:
    """底稿里存在的卷号集合（校验 scope 用）。"""
    return {int(v.get("index") or 0) for v in (parse_base(base).get("volumes") or [])}


def same_volume_structure(a: str, b: str) -> bool:
    """只比「卷数 + 卷号集合」。**卷名允许改**——`store._resync_volumes_from_synopsis`
    明确支持卷名回写，把卷名算进比对会把好稿误判成坏稿。真正危险的是卷数变了。"""
    pa, pb = parse_base(a), parse_base(b)
    va = {int(v.get("index") or 0) for v in (pa.get("volumes") or [])}
    vb = {int(v.get("index") or 0) for v in (pb.get("volumes") or [])}
    return va == vb


def check_base_intact(base: str, new: str, *, min_ratio: float = 0.85) -> tuple[bool, str]:
    """硬闸②：新稿有没有把底稿写残。返回 (是否通过, 说明)。

    只拦**灾难**（丢卷 / 卷变空 / 整体层丢了 / 缩水 15%），不拦「未点到的段落被
    微调」——模型为了前后一致常常必须微调，硬拦会把能用的稿子打成废稿。那种情况
    交给软闸 `section_deltas` 在差异窗里显式列出来。

    **新增卷放行**（2026-11-29 老板改口径）：不再有卷数闸——底稿每一卷都必须还在
    （丢卷闸），卷数变多（扩卷/拆卷，新卷号顺延）是合法结果；卷数变少必然触发
    丢卷闸。清空/缩水两道闸同样照旧。
    """
    base = (base or "").strip()
    new = (new or "").strip()
    if not new:
        return False, "新稿为空"
    if not base:
        return True, ""
    pb, pn = parse_base(base), parse_base(new)
    bev, nev = pb.get("volumes") or [], pn.get("volumes") or []
    b_map = {int(v.get("index") or 0): v for v in bev}
    n_map = {int(v.get("index") or 0): v for v in nev}
    if bev:
        missing = [i for i in b_map if i not in n_map]
        if missing:
            return False, "新稿丢了分卷" + "、".join(str(i) for i in sorted(missing))
        for i, vol in b_map.items():
            before = (vol.get("content") or "").strip()
            after = (n_map.get(i, {}).get("content") or "").strip()
            if before and not after:
                return False, f"分卷{i} 被清空了"
    if (pb.get("overview") or "").strip() and not (pn.get("overview") or "").strip():
        return False, "整体层被清空了"
    b_len, n_len = len(base), len(new)
    if b_len and n_len < int(b_len * float(min_ratio)):
        return False, f"新稿只有底稿的 {int(n_len / b_len * 100)}%（低于 {int(min_ratio * 100)}%，疑似丢内容）"
    return True, ""


def section_deltas(base: str, new: str, touched=None) -> list[dict]:
    """软闸：逐段字数增减表，标出「没点到却被改动」的段落。

    返回 [{"name":"整体层","before":n,"after":m,"delta":d,"touched":bool,"changed":bool}]。
    界面把它放差异窗顶部，并把「应用」按钮改成「应用（含未点到的改动）」+ 二次确认。
    """
    touched_set = set(touched or [])
    pb, pn = parse_base(base), parse_base(new)
    out = []
    bo = (pb.get("overview") or "").strip()
    no = (pn.get("overview") or "").strip()
    if bo or no:
        out.append({"name": "整体层", "before": len(bo), "after": len(no),
                    "delta": len(no) - len(bo), "touched": "整体层" in touched_set,
                    "changed": norm_text(bo) != norm_text(no)})
    b_map = {int(v.get("index") or 0): v for v in (pb.get("volumes") or [])}
    n_map = {int(v.get("index") or 0): v for v in (pn.get("volumes") or [])}
    for i in sorted(set(b_map) | set(n_map)):
        bo = (b_map.get(i, {}).get("content") or "").strip()
        no = (n_map.get(i, {}).get("content") or "").strip()
        name = f"分卷{i}"
        out.append({"name": name, "before": len(bo), "after": len(no),
                    "delta": len(no) - len(bo), "touched": name in touched_set,
                    "changed": norm_text(bo) != norm_text(no)})
    return out


def untracked_changes(deltas: list[dict]) -> list[dict]:
    """没点到却被改动的段落（差异窗二次确认的触发条件）。"""
    return [d for d in (deltas or []) if d.get("changed") and not d.get("touched")]


def base_digest(base: str) -> str:
    """底稿指纹（段落归一后 sha1）：查「提案之后老板有没有又改过总纲」。

    归一而非逐字：只差空白/标点不算改过（否则老板存一次文件就会误报）。
    """
    return hashlib.sha1(norm_text(base or "").encode("utf-8")).hexdigest()


def conflict_check(selected: list[dict]) -> tuple[str, list[str]]:
    """勾选后的冲突检查。返回 (level, notes)，level ∈ {"", "warn", "error"}。

    - 同一作用面 + 都「替换」→ error（模型会把两段互相覆盖，谁也落不了地）
    - 同一作用面 + 一替换一强化 → warn（可能被合并改写，效果打折）
    - 不同作用面 → 通过

    2026-11-27 六期 b：**条数本身不再报警**。原来「一次 >5 条」会 warn「偏多，
    会自动分批（每批最多 4 条）」，老板实测勾十几条一次发完全没问题，
    分批已取消（`idea_workbench_page.MAX_ABSORB_HINT = 0`）→ 这条提醒连同上限一起删。
    """
    notes: list[str] = []
    level = ""
    buckets: dict[str, list[dict]] = {}
    for card in selected or []:
        buckets.setdefault(str(card.get("scope") or ""), []).append(card)
    for scope, cards in buckets.items():
        if not scope:
            continue
        rels = [str(c.get("relation") or "") for c in cards]
        if rels.count("替换") >= 2:
            names = "、".join(f"「{c.get('title') or ''}」" for c in cards if c.get("relation") == "替换")
            notes.append(f"{scope} 有 {rels.count('替换')} 条都要「替换」：{names}，请二选一")
            level = "error"
        elif "替换" in rels and "强化" in rels:
            notes.append(f"{scope} 同时有「替换」和「强化」，可能被合并改写，效果会打折")
            level = level or "warn"
    return level, notes


def diagnose_failure(result: dict) -> tuple[str, str]:
    """失败归因：**别把拒答报成格式错**（换了模型后这条最容易被误报）。

    返回 (fail_kind, note)，fail_kind ∈ {"", "channel", "refusal", "truncated", "not_json"}。
    """
    res = result or {}
    if res.get("ok"):
        return "", ""
    # 注意：classify_channel_failure 返回的是**元组** (类型, 人话原因)，
    # 不是字符串——("","") 也是真值，直接 if 判断会把所有失败都当成渠道故障。
    try:
        from .pipeline import classify_channel_failure
        ch_kind, ch_reason = classify_channel_failure(res)
    except Exception:
        ch_kind, ch_reason = "", ""
    if ch_kind:
        return "channel", str(ch_reason or ch_kind)
    text = str(res.get("text") or "")
    fin = str(res.get("finish_reason") or "")
    if fin == "length" or res.get("truncated"):
        return "truncated", "输出被截断：条数调小，或换输出上限更大的模型"
    if _looks_refusal(text):
        return "refusal", "模型拒答（不是格式问题）：建议换模型，或检查该档案的破甲"
    err = str(res.get("error") or "").strip()
    return "not_json", ("输出不是合法 JSON：" + err) if err else "输出不是合法 JSON"


_REFUSAL_HINTS = ("我无法", "我不能", "抱歉", "很抱歉", "作为ai", "作为 ai",
                  "无法协助", "不能协助", "i can't", "i cannot", "i'm sorry", "im sorry",
                  "as an ai")


def _looks_refusal(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    try:
        from .pipeline import detect_silent_refusal
        if detect_silent_refusal(s):
            return True
    except Exception:
        pass
    head = s[:300].lower()
    return any(h in head for h in _REFUSAL_HINTS)


# =====================================================================
# 保存后的历史写回（吸收成功 → 卡片入库 + 计数 +1）
# =====================================================================

def save_to_library(cards, gstore, *, project_uuid="", project_title="") -> dict:
    """把点子存进素材库（只入库，**不计使用次数**）。返回 {卡下标: 全局卡 id}。

    同一份正文重复保存会命中 `idea_card_upsert` 的 sig_exact，复用原 id，不产生重复。
    """
    out: dict[int, int] = {}
    for idx, card in enumerate(cards or []):
        if not card:
            continue
        try:
            cid, _created = gstore.idea_card_upsert({
                "sig_core": card.get("sig_core") or "",
                "sig_exact": card.get("sig_exact") or "",
                "sig_text": card.get("sig_text") or "",
                "title": card.get("title") or "",
                "one_line": card.get("one_line") or str(card.get("body") or "")[:60],
                "lane": card.get("lane") or "",
                "scope": card.get("scope") or "",
                "device": card.get("device") or "",
                "card_json": json.dumps(_public_card(card), ensure_ascii=False),
                "kind": "idea",
                "dedup": 1,
                "source": card.get("source") or "officer",
                "source_project_uuid": project_uuid,
                "source_project_title": project_title,
                "officer_name": card.get("officer_name") or "",
            })
            out[idx] = int(cid)
        except Exception:
            continue
    return out


def persist_applied(cards: list[dict], gstore, *, batch_id: int, project_uuid: str,
                    project_title: str, version: int, project_card_ids: dict | None = None) -> dict:
    """吸收成功后把选中的点子写进全局库并记一次使用。

    返回 {卡下标: global_card_id}。`project_card_ids` 传入时沿用已有 id（重试不重复入库）。
    计数只在**真正落库之后**加（提案/入库/勾选都不加）。
    """
    out: dict[int, int] = {}
    for idx, card in enumerate(cards or []):
        try:
            cid = (project_card_ids or {}).get(idx) or 0
            if not cid:
                cid, _created = gstore.idea_card_upsert({
                    "sig_core": card.get("sig_core") or "",
                    "sig_exact": card.get("sig_exact") or "",
                    "sig_text": card.get("sig_text") or "",
                    "title": card.get("title") or "",
                    "one_line": card.get("one_line") or str(card.get("body") or "")[:60],
                    "lane": card.get("lane") or "",
                    "scope": card.get("scope") or "",
                    "device": card.get("device") or "",
                    "card_json": json.dumps(_public_card(card), ensure_ascii=False),
                    "kind": "idea",
                    "dedup": 1,
                    "source": card.get("source") or "officer",
                    "source_project_uuid": project_uuid,
                    "source_project_title": project_title,
                    "officer_name": card.get("officer_name") or "",
                })
            gstore.idea_card_bump(cid, batch_id=batch_id, project_uuid=project_uuid,
                                  project_title=project_title, version=version)
            out[idx] = int(cid)
        except Exception:
            continue
    return out


def rollback_applied(global_card_ids, gstore, *, batch_id: int) -> int:
    """回滚本批：把这一批加过的次数退回去。返回退回的条数。"""
    n = 0
    for cid in global_card_ids or []:
        try:
            gstore.idea_card_unbump(int(cid), batch_id)
            n += 1
        except Exception:
            continue
    return n
