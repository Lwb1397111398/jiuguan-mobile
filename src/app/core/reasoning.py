# -*- coding: utf-8 -*-
"""思考档位（reasoning effort）的唯一裁决点：语义档 → 各厂商方言。

为什么要有这个模块（2026-11-22，老板问「选最大是不是真的自适应最大」）：

旧实现把 `max` 当成「一个字节都不发，走渠道默认」，并假设「渠道默认就是它
允许的最高档」。这个假设是错的 —— 各家官方默认档普遍不是最高档：

  · Gemini 4 Neon        默认 HIGH   顶格 xhigh
  · Gemini 4 Carbon/Argon 默认 MEDIUM 顶格 high
  · DeepSeek V4.1 Flash  默认 high   顶格 max
  · OpenAI GPT-5.2       默认 medium 顶格 xhigh
  · 智谱 GLM-5.3         默认 max    （碰巧对）

同时 low/medium/high 也**不是通用三档**：真正全渠道都认的只有 low 和 high。
`medium` 在 DeepSeek/GLM 不存在（官方口径就近吞成 high），`max` 在 Gemini/OpenAI
不存在（它们的顶格叫 xhigh）。

历史红线的**实质**是「绝不许把最高档翻译成 high」——2026-09 那次是
`max → reasoning_effort=high`，而 GLM-5.3 的 high 实测只思考 43 token
（max 是 2294），且是当次稳定拒答的真因。显式发 `reasoning_effort=max`
等于 GLM-5.3 自己的默认值，安全。所以本模块的做法是：

  · 识别得出模型族 → 「最大」显式发该族的**官方顶格值**；
  · 识别不出 → 保持旧行为「什么都不发」（未知渠道不猜，安全兜底）。

纯逻辑模块（与 `dual_rules.py` 同级约束）：不 import Qt / Flet / requests /
sqlite3，不落库、不发网络、不读环境变量。桌面 `api.py` / `pipeline.py` 与手机端
共用同一份（`sync_core.py` 会把 core 整份复制过去）。
"""
from __future__ import annotations

# 档位由低到高。`off` 不是「档」，是「关掉思考」，但排在最前面方便 UI 降序展示。
LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
RANK = {name: i for i, name in enumerate(LEVELS)}

LEVEL_LABELS = {
    "off": "关闭",
    "minimal": "极低",
    "low": "低",
    "medium": "中",
    "high": "高",
    "xhigh": "极高",
    "max": "最大",
}

# 厂商方言：body 里到底放哪个字段
#   thinking+effort : {"thinking":{"type":"enabled"}, "reasoning_effort": x}
#   effort          : {"reasoning_effort": x}
#   thinking        : {"thinking":{"type":"enabled"}}（只认开关，不认档位）
#   generic         : {"reasoning_effort": x}（标准 OpenAI 兼容）
DIALECTS = ("thinking+effort", "effort", "thinking", "generic")

# ---------------------------------------------------------------------------
# 能力表
#
# `levels` 是**保守口径**：只放「保证被接受」的值，降级阶梯也只在这个集合里走。
# 宁可少放一个值（多降一级），也不要把没证据的值塞进去（一次 400 白跑一趟）。
#
# `top`   = 「最大」显式发什么；None = 不发（未知族安全兜底）。
# `alias` = 请求档位不在 levels 时就近取的目标；None = 不发档位。
#           方向每族独立：GLM 的 medium 向上到 high（取 low 等于关思考），
#           Gemini 3 的 xhigh 向下到 high，gpt-5.2-pro 的 low 向上到 medium。
# `off`   = 关闭档怎么发：{"emit":"drop"} 什么都不发 / {"emit":"low"} 关不掉降最低 /
#           {"emit":"none"} 发 reasoning_effort=none。
# ---------------------------------------------------------------------------

FAMILIES: dict[str, dict] = {
    # -- 智谱 ---------------------------------------------------------------
    "glm53": {
        "label": "智谱 GLM-5.3",
        "dialect": "thinking+effort",
        "levels": frozenset({"low", "high", "max"}),
        "top": "max",
        "default": "max",
        "alias": {"minimal": "low", "medium": "high", "xhigh": "max"},
        # 官方：GLM-5.3 不再支持 thinking.type=disabled，传入会 400 → 降最低档
        "off": {"emit": "low", "why": "该模型强制思考，关不掉（传 disabled 会 400）"},
    },
    "glm5": {
        "label": "智谱 GLM-5.2 系",
        "dialect": "thinking+effort",
        "levels": frozenset({"minimal", "low", "medium", "high", "xhigh", "max"}),
        "top": "max",
        "default": "max",
        "alias": {},
        "off": {"emit": "disabled", "why": "可关闭"},
    },
    "glm_legacy": {
        "label": "智谱 GLM-4 系",
        "dialect": "thinking+effort",
        "levels": frozenset({"low", "medium", "high"}),
        "top": None,          # 没证据说它的顶格叫什么 —— 不发，走渠道默认
        "default": "max",
        "alias": {"minimal": "low", "xhigh": None, "max": None},
        "off": {"emit": "disabled", "why": "可关闭"},
    },
    # -- DeepSeek ----------------------------------------------------------
    "deepseek_v4": {
        "label": "DeepSeek V4 系",
        "dialect": "thinking+effort",
        # 官方取值只有 low/high/max；medium→high、xhigh→high、ultra→max
        "levels": frozenset({"low", "high", "max"}),
        "top": "max",
        "default": "high",
        "alias": {"minimal": "low", "medium": "high", "xhigh": "high"},
        "off": {"emit": "disabled", "why": "可关闭"},
    },
    "deepseek_legacy": {
        "label": "DeepSeek 旧模型（只认开关）",
        "dialect": "thinking",
        "levels": frozenset(),
        "top": None,
        "default": "high",
        "alias": {name: None for name in LEVELS if name != "off"},
        "off": {"emit": "disabled", "why": "可关闭"},
    },
    # -- Google Gemini -----------------------------------------------------
    "gemini4_neon": {
        "label": "Gemini 4 Neon / Hydrogen",
        "dialect": "effort",
        # 官方：xhigh 只在 neon / hydrogen 上支持；默认 HIGH
        "levels": frozenset({"low", "medium", "high", "xhigh"}),
        "top": "xhigh",
        "default": "high",
        "alias": {"minimal": "low", "max": "xhigh"},
        "off": {"emit": "low", "why": "Gemini 4 关不掉思考，最低只能到「低」"},
    },
    "gemini4_carbon": {
        "label": "Gemini 4 Carbon / Argon",
        "dialect": "effort",
        # 官方：不支持 xhigh；默认 MEDIUM
        "levels": frozenset({"low", "medium", "high"}),
        "top": "high",
        "default": "medium",
        "alias": {"minimal": "low", "xhigh": "high", "max": "high"},
        "off": {"emit": "low", "why": "Gemini 4 关不掉思考，最低只能到「低」"},
    },
    "gemini3": {
        "label": "Gemini 3 系",
        "dialect": "effort",
        "levels": frozenset({"minimal", "low", "medium", "high"}),
        "top": "high",
        "default": "medium",
        "alias": {"xhigh": "high", "max": "high"},
        "off": {"emit": "minimal", "why": "Gemini 3 关不掉思考，最低到「极低」"},
    },
    "gemini25": {
        "label": "Gemini 2.5 系",
        "dialect": "effort",
        "levels": frozenset({"minimal", "low", "medium", "high"}),
        "top": "high",
        "default": "high",
        "alias": {"xhigh": "high", "max": "high"},
        # 2.5 Flash 可以 reasoning_effort=none；2.5 Pro 不行（会 400 → 自动降级兜底）
        "off": {"emit": "none", "why": "2.5 Flash 可关闭；2.5 Pro 不支持，会被自动降级"},
    },
    # -- OpenAI ------------------------------------------------------------
    "openai52": {
        "label": "OpenAI GPT-5.2",
        "dialect": "effort",
        # 官方：none/low/medium/high/xhigh；默认 medium
        "levels": frozenset({"low", "medium", "high", "xhigh"}),
        "top": "xhigh",
        "default": "medium",
        "alias": {"minimal": "low", "max": "xhigh"},
        "off": {"emit": "none", "why": "可关闭（reasoning_effort=none）"},
    },
    "openai52_pro": {
        "label": "OpenAI GPT-5.2 Pro",
        "dialect": "effort",
        # 官方：只支持 medium/high/xhigh —— 连 low 都没有
        "levels": frozenset({"medium", "high", "xhigh"}),
        "top": "xhigh",
        "default": "medium",
        "alias": {"off": "medium", "minimal": "medium", "low": "medium", "max": "xhigh"},
        "off": {"emit": "medium", "why": "该模型最低就是「中」，关不掉"},
    },
    "openai_reasoning": {
        "label": "OpenAI o 系推理模型",
        "dialect": "effort",
        # 官方：早期推理模型只支持 low/medium/high
        "levels": frozenset({"low", "medium", "high"}),
        "top": "high",
        "default": "medium",
        "alias": {"minimal": "low", "xhigh": "high", "max": "high"},
        "off": {"emit": "low", "why": "o 系关不掉思考，最低到「低」"},
    },
    # -- 只认开关的聚合渠道（阿里云百炼 / 硅基流动等） -----------------------
    "thinking_only": {
        "label": "只认思考开关的渠道",
        "dialect": "thinking",
        "levels": frozenset(),
        "top": None,
        "default": None,
        "alias": {name: None for name in LEVELS if name != "off"},
        "off": {"emit": "disabled", "why": "可关闭"},
    },
    # -- 域名认得出来但型号不明的两家（顶格不敢猜，保守） -------------------
    "gemini_unknown": {
        "label": "Gemini（型号未识别）",
        "dialect": "effort",
        "levels": frozenset({"low", "medium", "high"}),
        "top": None,
        "default": None,
        "alias": {"minimal": "low", "xhigh": None, "max": None},
        "off": {"emit": "low", "why": "Gemini 关不掉思考"},
    },
    "openai_unknown": {
        "label": "OpenAI（型号未识别）",
        "dialect": "effort",
        "levels": frozenset({"low", "medium", "high"}),
        "top": None,
        "default": None,
        "alias": {"minimal": "low", "xhigh": None, "max": None},
        # 旧行为对非 thinking 类渠道的 off 是「什么都不发」，保持兼容
        "off": {"emit": "drop", "why": "未知型号不发送关闭参数"},
    },
    # -- 兜底：与 2026-09 之后的旧行为完全一致 ------------------------------
    "unknown": {
        "label": "未识别模型族",
        "dialect": "generic",
        "levels": frozenset({"low", "medium", "high"}),
        "top": None,          # ← 安全兜底：不猜顶格
        "default": None,
        "alias": {"minimal": "low", "xhigh": None, "max": None},
        "off": {"emit": "drop", "why": "未知渠道不发送关闭参数"},
    },
}

# model 名规则：按顺序匹配，先具体后宽泛（`glm-5.3` 必须排在 `glm-5` 前面）
_MODEL_RULES = (
    ("gemini-4-neon", "gemini4_neon"),
    ("gemini-4-hydrogen", "gemini4_neon"),
    ("gemini-4-carbon", "gemini4_carbon"),
    ("gemini-4-argon", "gemini4_carbon"),
    ("gemini-3", "gemini3"),
    ("gemini-2.5", "gemini25"),
    ("glm-5.3", "glm53"),
    ("glm-5.2", "glm5"),
    ("glm-5", "glm5"),
    ("glm-4", "glm_legacy"),
    ("charglm", "glm_legacy"),
    ("deepseek-v4", "deepseek_v4"),
    ("deepseek-flash", "deepseek_v4"),
    ("deepseek-reasoner", "deepseek_v4"),
    ("deepseek-chat", "deepseek_legacy"),
    ("deepseek", "deepseek_legacy"),
    ("gpt-5.2-pro", "openai52_pro"),
    ("gpt-5.2", "openai52"),
    ("o1", "openai_reasoning"),
    ("o3", "openai_reasoning"),
    ("o4", "openai_reasoning"),
)

# 域名规则：只在 model 名认不出时兜底，且**只给族系 + 保守子族**。
# 中转站一个域名跑几十个族（siliconflow / one-api），域名只说明谁转发，
# model 名才决定参数方言 —— 所以这一层必须排在 model 之后。
_HOST_RULES = (
    ("generativelanguage.googleapis.com", "gemini_unknown"),
    ("aiplatform.googleapis.com", "gemini_unknown"),
    ("api.openai.com", "openai_unknown"),
    ("bigmodel.cn", "glm_legacy"),
    ("bigmodel", "glm_legacy"),
    ("api.deepseek.com", "deepseek_legacy"),
    ("dashscope", "thinking_only"),
    ("aliyun", "thinking_only"),
    ("siliconflow", "thinking_only"),
)


def normalize_level(value) -> str:
    """脏值 / 空串 / None → 'max'（与库默认值一致，绝不抛异常）。"""
    text = str(value or "").strip().lower()
    return text if text in RANK else "max"


def spec(family: str) -> dict:
    """取族规格。**调用方只读，不许改**（常量表，改了会影响全进程）。"""
    return FAMILIES.get(str(family or ""), FAMILIES["unknown"])


def family_of(base_url: str, model: str, override: str = "") -> str:
    """识别模型族。

    优先级（命中即止）：显式覆盖 → model 名 → base_url 域名 → unknown。
    model 名优先于域名：中转站一个域名跑几十个族，只有 model 名能说明方言。
    """
    forced = str(override or "").strip()
    if forced in FAMILIES:
        return forced

    name = str(model or "").lower()
    for needle, fam in _MODEL_RULES:
        if needle in name:
            return fam

    host = str(base_url or "").lower()
    for needle, fam in _HOST_RULES:
        if needle in host:
            return fam
    return "unknown"


def _render(sp: dict, value: str) -> dict:
    """把具体值按方言装成 body 片段。"""
    dialect = sp.get("dialect")
    if dialect == "thinking":
        return {"thinking": {"type": "enabled"}}
    if dialect == "thinking+effort":
        return {"thinking": {"type": "enabled"}, "reasoning_effort": value}
    return {"reasoning_effort": value}


def _thinking_only(sp: dict) -> dict:
    """不发档位时，思考开关还要不要发。"""
    if sp.get("dialect") in ("thinking", "thinking+effort"):
        return {"thinking": {"type": "enabled"}}
    return {}


def plan(level: str, family: str) -> dict:
    """七档 + 族 → 本次应发的思考参数。纯函数，无副作用。

    返回结构是本模块唯一的对外契约，UI / 日志 / 落库都读它：

        family / label      族 id 与中文名
        requested           用户档案里选的档位（七档之一）
        effective           实际送出的档位值；'' = 没送档位
        supported           requested 是否落在该族支持集合里
        clamped             exact / up / down / none
        emit                explicit（真发了档位）/ default（走渠道默认）/ dropped
        body                直接 p.update() 进请求体的字典
        top                 该族「最大」应发的值；None = 不发
        levels              该族支持集合（元组，升序）
        dialect             方言
        off_why             「关闭」被降级时的原因（人话，空串 = 真关了）
    """
    lv = normalize_level(level)
    sp = spec(family)
    levels = sp.get("levels") or frozenset()
    out = {
        "family": str(family or "unknown"),
        "label": sp.get("label") or "未识别模型族",
        "requested": lv,
        "effective": "",
        "supported": lv in levels,
        "clamped": "exact",
        "emit": "dropped",
        "body": {},
        "top": sp.get("top"),
        "levels": tuple(x for x in LEVELS if x in levels),
        "dialect": sp.get("dialect") or "generic",
        "off_why": "",
    }

    if lv == "off":
        off_spec = sp.get("off") or {"emit": "drop"}
        action = off_spec.get("emit") or "drop"
        if action == "drop":
            out["emit"] = "dropped"
            return out
        if action == "disabled":
            # 该渠道支持真关闭：发 thinking.type=disabled
            out["effective"] = "off"
            out["emit"] = "explicit"
            out["body"] = {"thinking": {"type": "disabled"}}
            return out
        if action == "none":
            out["effective"] = "none"
            out["emit"] = "explicit"
            out["body"] = {"reasoning_effort": "none"}
            return out
        # 其余动作 = 关不掉，降到该族最低档（如 GLM-5.3 只能到 low）
        target = action if action in RANK else "low"
        out["effective"] = target
        out["emit"] = "explicit"
        out["clamped"] = "up"
        out["supported"] = False
        out["body"] = _render(sp, target)
        out["off_why"] = off_spec.get("why") or "该模型关不掉思考"
        return out

    if lv in levels:
        out["effective"] = lv
        out["emit"] = "explicit"
        out["body"] = _render(sp, lv)
        return out

    # 不在支持集合里 → 就近取（方向由各族 alias 决定，不做统一 clamp）
    alias = sp.get("alias") or {}
    target = alias.get(lv)
    if target is None:
        body = _thinking_only(sp)
        out["effective"] = ""
        out["emit"] = "default"
        out["clamped"] = "none"
        out["body"] = body
        return out
    if target not in RANK:
        body = _thinking_only(sp)
        out["effective"] = ""
        out["emit"] = "default"
        out["clamped"] = "none"
        out["body"] = body
        return out
    out["effective"] = target
    out["emit"] = "explicit"
    out["clamped"] = "up" if RANK[target] > RANK[lv] else "down"
    out["body"] = _render(sp, target)
    return out


def next_lower(level: str, family: str) -> str | None:
    """降级阶梯的下一档：该族支持集合里**严格更小**的最高一档。

    严格递减是结构保证（不做来回跳），所以调用方不需要防环。
    已经没有更低的（或本来就不支持任何档位）时返回 None。
    """
    lv = normalize_level(level)
    if lv == "off":
        return None
    levels = spec(family).get("levels") or frozenset()
    current = RANK[lv]
    lower = [x for x in levels if RANK[x] < current]
    if not lower:
        return None
    return max(lower, key=lambda x: RANK[x])


# ---------------------------------------------------------------------------
# HTTP 失败分类：区分「字段整个不认」与「字段认但值不合法」
# ---------------------------------------------------------------------------

_VALUE_MARKERS = (
    "invalid value", "unsupported value", "not supported for", "must be one of",
    "expected one of", "allowed values", "invalid enum", "out of range",
    "无效", "取值",
)
_FIELD_MARKERS = (
    "unknown parameter", "unrecognized parameter", "unexpected field",
    "additional propert", "extra fields", "not permitted", "no such parameter",
    "未知参数",
)
_REASON_WORDS = ("reasoning", "thinking", "effort")
# 只认参数校验类状态码。401/403 是认证、429 是额度、5xx 是上游故障 —— 这些
# 不代表「档位不支持」，绝不能因此降档（否则会把一次额度问题当成渠道能力问题）。
_PARAM_STATUS = (400, 404, 405, 422)


def classify_error(status: int, body: str) -> tuple[str, str]:
    """HTTP 失败 → (scope, kind)。

    scope: 'effort'（只怪档位字段）/ 'thinking'（只怪开关字段）/
           'all'（整组思考参数）/ 'none'（与思考无关）
    kind : 'value'（值不合法 → 可以降一档重试）/ 'field'（字段不认 → 摘掉）/
           'none'
    """
    try:
        code = int(status)
    except (TypeError, ValueError):
        return ("none", "none")
    if code not in _PARAM_STATUS:
        return ("none", "none")
    text = str(body or "").lower()
    if not any(word in text for word in _REASON_WORDS):
        return ("none", "none")

    has_effort = ("reasoning_effort" in text) or ("reasoning" in text) or ("effort" in text)
    has_thinking = "thinking" in text
    if has_effort and not has_thinking:
        scope = "effort"
    elif has_thinking and not has_effort:
        scope = "thinking"
    else:
        scope = "all"

    # 值优先：`unsupported value for reasoning_effort` 同时含两个关键词，
    # 必须先判成「值不合法」，否则会被当成字段不认而直接摘掉整组。
    if any(marker in text for marker in _VALUE_MARKERS):
        return (scope, "value")
    if any(marker in text for marker in _FIELD_MARKERS):
        return (scope, "field")
    if ("unsupported" in text) or ("不支持" in text) or ("not supported" in text):
        return (scope, "field")
    # 兜底：只要 400 文案提到了思考字段、又说不出具体哪里错，就按「字段不认」
    # 处理 —— 与 2026-11-21 之前的旧判据等价（那时命中 thinking 一词就摘参数）。
    return (scope, "field")


# ---------------------------------------------------------------------------
# 人话描述（日志 / UI 提示共用）
# ---------------------------------------------------------------------------

def _body_desc(body: dict) -> str:
    if not body:
        return "不发送"
    parts = []
    thinking = body.get("thinking") or {}
    if thinking:
        parts.append("思考开" if thinking.get("type") == "enabled" else "思考关")
    effort = body.get("reasoning_effort")
    if effort:
        parts.append("档位=%s" % effort)
    return " + ".join(parts) or "不发送"


def describe(p: dict) -> str:
    """一句话说明本次实际怎么发（档案页提示 / 日志）。"""
    if not isinstance(p, dict):
        return ""
    label = p.get("label") or p.get("family") or "未识别模型族"
    req = p.get("requested") or ""
    req_txt = LEVEL_LABELS.get(req, req or "?")
    if p.get("emit") == "dropped":
        return "%s：「%s」不发送任何思考参数" % (label, req_txt)
    if p.get("emit") == "default":
        body = p.get("body") or {}
        tail = "（只发思考开关）" if body else ""
        return "%s：「%s」不显式指定档位，走渠道默认%s" % (label, req_txt, tail)
    eff = p.get("effective") or ""
    if eff == req:
        return "%s：「%s」→ %s" % (label, req_txt, _body_desc(p.get("body") or {}))
    if eff == "none":
        return "%s：「关闭」→ 关掉思考（reasoning_effort=none）" % label
    eff_txt = LEVEL_LABELS.get(eff, eff)
    if p.get("off_why"):
        return "%s：%s，已降到「%s」" % (label, p["off_why"], eff_txt)
    direction = "就近升为" if p.get("clamped") == "up" else "就近降为"
    return "%s：该渠道不支持「%s」，%s「%s」" % (label, req_txt, direction, eff_txt)


def describe_trace(resp: dict) -> str:
    """把一次调用的档位痕迹压成一句话，写进 request_logs.reasoning_trace。"""
    if not isinstance(resp, dict):
        return ""
    family = str(resp.get("reasoning_family") or "")
    requested = str(resp.get("reasoning_requested") or "")
    effective = str(resp.get("reasoning_effective") or "")
    trace = resp.get("reasoning_trace") or []
    if not family and not requested:
        return ""
    head = "%s req=%s eff=%s" % (family or "-", requested or "-", effective or "-")
    if not trace:
        return head
    steps = []
    for item in trace:
        if not isinstance(item, dict):
            continue
        why = item.get("why") or ""
        field = item.get("field") or ""
        if field:
            why = "%s:%s" % (why, field)
        steps.append("%s→%s(%s %s)" % (
            item.get("from") or "?", item.get("to") or "-",
            item.get("status") or "", why))
    return (head + " | " + " ".join(steps)).replace("  ", " ").strip()


# ---------------------------------------------------------------------------
# 逃生舱：逐字复刻 2026-11-22 之前的旧逻辑
#
# 只在 `reasoning_engine=legacy` 时走（全局设置，不暴露 UI）。用于某家中转站把
# 显式顶格转发坏了、临时退回「最大=什么都不发」的旧行为，不必重新打包。
# ---------------------------------------------------------------------------

def legacy_plan(level: str, base_url: str, model: str) -> dict:
    """旧实现的行为快照（`api.py` 2026-11-05 ~ 2026-11-21 版本）。"""
    mode = normalize_level(level)
    # 旧实现只有五档；新增的 minimal/xhigh 就近折叠
    if mode == "minimal":
        mode = "low"
    elif mode == "xhigh":
        mode = "max"

    provider = ("%s %s" % (base_url or "", model or "")).lower()
    uses_thinking = any(name in provider for name in (
        "deepseek", "dashscope", "aliyun", "bigmodel", "siliconflow"))
    zhipu = ("bigmodel" in provider) or ("glm-5" in provider)

    body: dict = {}
    effective = ""
    emit = "dropped"
    clamped = "exact"
    off_why = ""

    if mode == "off":
        if uses_thinking:
            if "glm-5.3" in str(model or "").lower():
                body = {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
                effective = "low"
                clamped = "up"
                off_why = "该模型强制思考，关不掉（传 disabled 会 400）"
            else:
                body = {"thinking": {"type": "disabled"}}
        emit = "explicit" if body else "dropped"
    elif mode == "max":
        # 旧行为：不显式指定档位（thinking 类渠道仍要发开关）
        body = {"thinking": {"type": "enabled"}} if uses_thinking else {}
        emit = "default"
    else:
        if zhipu:
            body = {"thinking": {"type": "enabled"},
                    "reasoning_effort": "high" if mode == "medium" else mode}
        elif uses_thinking:
            body = {"thinking": {"type": "enabled"}}
        else:
            body = {"reasoning_effort": mode}
        effective = mode
        emit = "explicit"
        asked = normalize_level(level)
        if mode == asked:
            clamped = "exact"
        else:
            clamped = "up" if RANK[mode] > RANK[asked] else "down"

    return {
        "family": "legacy",
        "label": "旧版映射",
        "requested": normalize_level(level),
        "effective": effective,
        "supported": bool(effective),
        "clamped": clamped,
        "emit": emit,
        "body": body,
        "top": None,
        "levels": (),
        "dialect": "legacy",
        "off_why": off_why,
    }
