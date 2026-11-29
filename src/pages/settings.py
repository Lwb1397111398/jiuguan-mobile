# -*- coding: utf-8 -*-
"""设置页：全局工具设置（与桌面版 settings_dialog 一一对应）。

存储后端三种，与桌面完全一致：
- 全局（app.db meta）：绝大多数设置，跨项目共享；
- 项目级（project.db settings）：人物/实体沉睡章数、设定库每类上限，随作品走，
  未打开项目时禁用（禁用而非隐藏，让用户知道「有这么个设置、只是还没项目」）；
- 应用级（config.json）：自动备份三项（跟随本机，不随项目）。
"""
import flet as ft

import theme as T
from widgets import hint, toast
from bridge import run_bg

# 草稿自检阶段（键值与 core 的 draft_check_stages 一致）
STAGES = [("synopsis", "总纲"), ("volume", "分卷"), ("outline", "大纲"),
          ("detail", "细纲"), ("prose", "正文")]


def _clamp_int(text, lo, hi, default):
    """数字框容错：空/非数字回默认，越界夹到区间内（与桌面 setRange 同效）。"""
    try:
        v = int(float(str(text).strip()))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _clamp_float(text, lo, hi, default):
    try:
        v = float(str(text).strip())
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


class SettingsPage:
    def __init__(self, page, session, on_back=None, on_open_templates=None):
        self.page = page
        self.session = session
        self.on_back = on_back
        self.on_open_templates = on_open_templates
        self.on_refresh = None
        self._writers = []              # [(target, key, 取值函数)]
        self._widgets = {}              # key -> 控件（测试与单控件刷新用）
        self._embed_key = None          # 嵌入密钥框（build 时创建）
        self._embed_result = ft.Text("", size=12)   # 跨重建保留测试结果

    # ---------- 读 ----------

    def _g(self, key, default=""):
        try:
            return self.session.app.gstore.get_global_setting(key, default)
        except Exception:
            return default

    def _p(self, key, default=""):
        st = self.session.store
        if st is None:
            return default
        try:
            return st.get_setting(key, default)
        except Exception:
            return default

    def _a(self, key, default=""):
        try:
            return self.session.app.get_setting(key, default)
        except Exception:
            return default

    def _gi(self, key, default):
        try:
            return int(float(str(self._g(key, default) or default)))
        except (TypeError, ValueError):
            return default

    def _gf(self, key, default):
        try:
            return float(str(self._g(key, default) or default))
        except (TypeError, ValueError):
            return default

    def _pi(self, key, default):
        try:
            return int(float(str(self._p(key, default) or default)))
        except (TypeError, ValueError):
            return default

    # ---------- 控件工厂（构造即登记保存动作） ----------

    def _reg(self, target, key, fn, ctrl=None):
        self._writers.append((target, key, fn))
        if ctrl is not None:
            self._widgets[key] = ctrl

    def _sw(self, target, key, label, value, desc=""):
        widget, sw = T.switch_row(label, bool(value), desc=desc)
        self._reg(target, key, lambda: "1" if sw.value else "0", sw)
        return widget

    def _num(self, target, key, label, value, lo, hi, desc="", is_float=False):
        # 标签走 field_group（标签在框外）：Flet 的 floating label 会压在描边上，
        # 而且和下方说明摞成三层字。见 theme.field_group 的注释。
        tf = T.field("", str(value), dense=True)
        tf.keyboard_type = ft.KeyboardType.NUMBER
        if is_float:
            self._reg(target, key,
                      lambda: str(_clamp_float(tf.value, lo, hi, value)), tf)
        else:
            self._reg(target, key,
                      lambda: str(_clamp_int(tf.value, lo, hi, value)), tf)
        return T.field_group(tf, label, desc)

    def _dd(self, target, key, label, value, options, desc=""):
        # 裸 Dropdown + 独立小灰字标签：T.select(label=...) 返回的是 Column，
        # 而这里要把控件登记进 _writers 供保存时读 .value（Column 没有 value）。
        dd = T.select("", str(value), options)
        self._reg(target, key, lambda: str(dd.value or value), dd)
        return T.field_group(dd, label, desc)

    def _text(self, target, key, label, value, desc="", multiline=False,
              lines=3, password=False, on_clear=False, normalize_default=None):
        tf = T.field("", str(value or ""), multiline=multiline,
                     min_lines=lines if multiline else None,
                     max_lines=lines if multiline else None,
                     size=12 if multiline else 13, dense=not multiline)
        if password:
            tf.password = True
            tf.can_reveal_password = True

        def _val():
            raw = tf.value or ""
            # 归一化（2026-11-05，去 AI 味提示词栏用）：与内置默认相同 / 纯空白
            # → 写空串（留空 = 用内置默认），避免把默认全文固化进 app.db。
            # normalize_default=None 时行为与旧版完全一致（其它设置项不受影响）。
            if normalize_default is not None and (
                    not raw.strip() or raw.strip() == normalize_default.strip()):
                return ""
            return raw

        self._reg(target, key, _val, tf)
        body = T.field_group(tf, label, desc)
        if on_clear:
            body.controls.append(ft.Row([
                ft.Text("留空 = 使用内置默认", size=11, color=T.muted()),
                T.ghost("清空", on_click=lambda e: self._clear(tf)),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN, spacing=T.GAP_S))
        return body

    def _clear(self, tf):
        tf.value = ""
        self.page.update()

    @staticmethod
    def _card(title, controls, desc=""):
        body = []
        if desc:
            body.append(hint(desc))
        body.extend(controls)
        return T.card(ft.Column(
            [ft.Text(title, size=14, weight=ft.FontWeight.W_600)] + body,
            spacing=T.GAP_S,
            # 卡片内也要横向撑满：TextField/Dropdown 在 Column 里默认按内容宽度，
            # 不拉伸会出现「同一张卡里输入框一宽一窄」（截图验证过）。
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH))

    # ---------- 保存 ----------

    def _save(self, e=None):
        skipped = 0
        written = 0
        for target, key, fn in self._writers:
            if target == "p" and self.session.store is None:
                skipped += 1
                continue
            try:
                val = fn()
            except Exception:
                continue
            try:
                if target == "g":
                    self.session.app.gstore.set_global_setting(key, val)
                elif target == "p":
                    self.session.store.set_setting(key, val)
                else:
                    self.session.app.set_setting(key, val)
                written += 1
            except Exception as ex:
                toast(self.page, f"「{key}」保存失败：{ex}", error=True)
                return
        # 嵌入密钥密文存储：留空表示保留原值（与桌面一致）
        key_txt = (self._embed_key.value or "").strip() if self._embed_key else ""
        if key_txt:
            try:
                from app.core.api import encrypt_key
                self.session.app.gstore.set_global_setting(
                    "embed_api_key", encrypt_key(key_txt))
                written += 1
                self._embed_key.value = ""
            except Exception as ex:
                toast(self.page, f"嵌入密钥保存失败：{ex}", error=True)
                return
        msg = f"设置已保存（{written} 项）"
        if skipped:
            msg += f"；{skipped} 项需先打开项目"
        toast(self.page, msg)

    # ---------- 嵌入接口动作 ----------

    def _embed_key_value(self):
        """当前生效的嵌入密钥明文：输入框优先，否则解密库里的密文。"""
        txt = (self._embed_key.value or "").strip()
        if txt:
            return txt
        try:
            from app.core.api import decrypt_key
            return decrypt_key(self._g("embed_api_key", ""))
        except Exception:
            return ""

    def _fetch_embed(self, e):
        url = (self._embed_url.value or "").strip()
        if not url:
            toast(self.page, "请先填写嵌入接口地址", error=True)
            return
        key = self._embed_key_value()
        toast(self.page, "正在获取嵌入模型列表…")

        def job():
            from app.core.embedding import list_embedding_models
            return list_embedding_models(url, key)

        def done(r):
            if not isinstance(r, dict) or not r.get("ok"):
                toast(self.page, str((r or {}).get("message") or "获取失败"),
                      error=True)
                return
            models = r.get("models") or []
            if not models:
                toast(self.page, "服务方未返回任何模型", error=True)
                return
            self._pick_embed_model(models)
        run_bg(self.page, job, done)

    def _pick_embed_model(self, models):
        def _pick(item):
            self._embed_model.value = item
            self.page.pop_dialog()
            self.page.update()

        rows = [T.menu_row(ft.Icons.MODEL_TRAINING, m.get("id", ""),
                           on_click=(lambda ev, i=m.get("id", ""): _pick(i)))
                for m in models]
        T.sheet(self.page, "选择嵌入模型", rows, height=420,
                subtitle_text=f"共 {len(models)} 个可用模型")

    def _test_embed(self, e):
        url = (self._embed_url.value or "").strip()
        model = (self._embed_model.value or "").strip()
        key = self._embed_key_value()
        self._embed_result.value = "正在测试嵌入接口…"
        self._embed_result.color = T.muted()
        self.page.update()

        def job():
            from app.core.embedding import test_embedding
            return test_embedding(url, key, model)

        def done(r):
            r = r if isinstance(r, dict) else {}
            if r.get("ok"):
                self._embed_result.color = T.success()
                self._embed_result.value = r.get("message") or "连接成功"
            else:
                self._embed_result.color = T.danger()
                self._embed_result.value = (r.get("error") or r.get("message")
                                            or "测试失败")
            try:
                self.page.update()
            except Exception:
                pass
        run_bg(self.page, job, done)

    # ---------- 构建 ----------

    def build(self) -> ft.Control:
        self._writers = []      # 每次重建重置登记表（避免重复保存）
        self._widgets = {}
        g = self._g
        # 常量一律从 app.core 延迟导入，不得在 src/ 自带副本。
        # 依赖 sync_core.py 已把内核同步过来（构建前 --check 必须为 0）。
        from app.core.anti_ai_taste import DEAI_DEFAULT_TEXT

        # ---- 前文注入 ----
        inject = self._card("前文注入", [
            self._num("g", "context_inject_k", "最近 K 章", self._gi("context_inject_k", 1),
                      1, 3, "生成/改写时携带前文的范围"),
            self._dd("g", "context_inject_mode", "每章模式",
                     g("context_inject_mode", "tail"),
                     [("full", "完整全文"), ("tail", "章末截取"),
                      ("summary", "仅摘要")]),
            self._num("g", "context_inject_chars", "截取字数（章末截取时）",
                      self._gi("context_inject_chars", 3000), 500, 20000,
                      "每章最多带多少字"),
        ])

        # ---- 章节动态与记忆联动 ----
        has_proj = self.session.has_project
        memdesc = "" if has_proj else "（需先打开项目：这些设置随作品保存）"
        mem = self._card("章节动态与记忆联动", [
            self._sw("g", "chapter_dynamics", "本章动态",
                     g("chapter_dynamics", "1") == "1",
                     "每块确认后自动提取本章动态"),
            self._sw("g", "auto_lore_import", "归档后自动导入设定库",
                     g("auto_lore_import", "1") == "1",
                     "把记忆里的新人物/新实体同步进设定库（关掉则只提醒）"),
            self._num("p", "auto_seal_gap", "人物沉睡章数", self._pi("auto_seal_gap", 8),
                      0, 50, "连续 N 章未出场则不再注入（0=从不沉睡）" + memdesc),
            self._num("p", "auto_entity_gap", "实体沉睡章数", self._pi("auto_entity_gap", 3),
                      0, 50, "地点/物品/术语同理" + memdesc),
            self._num("p", "lore_per_category_cap", "设定每类上限",
                      self._pi("lore_per_category_cap", 40), 0, 500,
                      "每类最多注入条数（0=不限）" + memdesc),
        ])

        # ---- 估算与重试 ----
        est = self._card("估算与重试", [
            self._num("g", "token_ratio", "token 估算系数",
                      self._gf("token_ratio", 0.75), 0.3, 2.0,
                      "字符数 × 系数 = 估算 token", is_float=True),
            self._num("g", "ctx_reserve_ratio", "上下文可用比例",
                      self._gf("ctx_reserve_ratio", 0.75), 0.3, 1.0,
                      "按模型上限留多少比例用于输入", is_float=True),
            self._num("g", "memory_retries", "记忆提取解析重试", self._gi("memory_retries", 3),
                      0, 6, "AI 返回的 JSON 解析失败时重试次数"),
            self._num("g", "api_retries", "网络失败重试", self._gi("api_retries", 1), 0, 5),
            self._num("g", "log_retention", "日志保留条数", self._gi("log_retention", 500),
                      0, 5000, "超出自动删最旧（0=不清理）"),
        ])

        # ---- 防截断 ----
        anti = self._card("防截断", [
            self._sw("g", "anti_truncate_enabled", "AI 截断时自动续写",
                     g("anti_truncate_enabled", "0") == "1",
                     "仅对正文与改写生效（JSON 类任务不续写）"),
            self._num("g", "anti_truncate_rounds", "最多续写轮数",
                      self._gi("anti_truncate_rounds", 2), 1, 5),
            self._sw("g", "end_mark_enabled", "要求输出完成标志",
                     g("end_mark_enabled", "1") == "1",
                     "要求 AI 以【生成完毕】收尾，无标志即判定未写完（自动剥离）"),
        ])

        # ---- 继续生成 / 日志续写：思考降档开关（与桌面同一全局键）----
        cont = self._card("继续生成 / 日志续写", [
            self._sw("g", "continue_low_thinking",
                     "续写时自动把思考强度降到「低」",
                     g("continue_low_thinking", "1") == "1",  # _sw 内 bool("0") 会是 True
                     "照上一轮的思考接着写、不再深入思考；只在确实带上思考的续写轮生效。"
                     "各渠道对「低」的实现不同，若发现更容易拒答，关掉即可。"),
        ])

        # ---- 草稿自检 ----
        stages_cur = [s.strip() for s in
                      str(g("draft_check_stages", "") or "").split(",") if s.strip()]
        boxes = {}
        for key, label in STAGES:
            boxes[key] = ft.Checkbox(label=label, value=(key in stages_cur))
        self._reg("g", "draft_check_stages",
                  lambda: ",".join(k for k, _ in STAGES if boxes[k].value), boxes)
        draft = self._card("草稿自检", [
            hint("勾选的阶段会让 AI 先写「草稿」再出自检，减少跑偏与夹带解释。"),
            ft.Row(list(boxes.values()), wrap=True, spacing=10),
            self._text("g", "draft_check_extra", "通用附加检查项",
                       g("draft_check_extra", ""),
                       "每行一条，追加进所有勾选阶段的自检清单",
                       multiline=True, lines=3),
            self._dd("g", "draft_check_prose_mode", "草稿模式",
                     g("draft_check_prose_mode", "full"),
                     [("full", "全量草稿（先写完草稿再正文）"),
                      ("interleaved", "穿插草稿（分段边写边查）")]),
            self._dd("g", "draft_check_density", "穿插密度",
                     g("draft_check_density", "standard"),
                     [("dense", "密集"), ("standard", "标准"), ("sparse", "稀疏")]),
        ])
        stage_cards = []
        for key, label in STAGES:
            stage_cards.append(self._card(f"「{label}」专属", [
                self._text("g", f"draft_check_extra_{key}", "附加检查项",
                           g(f"draft_check_extra_{key}", ""),
                           "只对该阶段生效，每行一条",
                           multiline=True, lines=2),
                self._text("g", f"draft_checklist_{key}", "自定义自检清单",
                           g(f"draft_checklist_{key}", ""),
                           "替换内置清单，每行一条", multiline=True, lines=3,
                           on_clear=True),
            ]))

        # ---- 去 AI 味·可读性护栏（生成期事前预防，与桌面「去 AI 味」tab 同源）----
        # 注意：与下面的「文风审校」套话清单、以及整章改写的十四类病灶是两回事，
        # 那两个是稿子写完后的事后检测/改写，本卡片管「写的时候就别压太密」。
        deai = self._card("去 AI 味（生成期预防）", [
            self._sw("g", "deai_enabled", "启用去 AI 味护栏",
                     g("deai_enabled", "1") == "1",   # _sw 内 bool("0") 会是 True，必须传 bool
                     "注入全部创作环节（总纲/分卷/大纲/细纲/正文/改写）；"
                     "检查/审校/记忆提取不注入"),
            self._text("g", "deai_text", "提示词文案",
                       g("deai_text", "") or DEAI_DEFAULT_TEXT,
                       "可编辑，对所有项目生效并随全量备份同步；留空 = 使用内置中文版默认",
                       multiline=True, lines=6, on_clear=True,
                       normalize_default=DEAI_DEFAULT_TEXT),
        ])

        # ---- 文风审校 ----
        style = self._card("文风审校", [
            self._text("g", "style_cliches", "套话清单", g("style_cliches", ""),
                       "每行一条，审校时命中即提示（留空使用内置常见套话）",
                       multiline=True, lines=4, on_clear=True),
        ])

        # ---- 嵌入模型 ----
        self._embed_url = T.field("", g("embed_base_url", ""), dense=True)
        self._embed_key = T.field("", "", dense=True)
        self._embed_key.password = True
        self._embed_key.can_reveal_password = True
        self._embed_model = T.field("", g("embed_model", ""), dense=True)
        self._reg("g", "embed_base_url", lambda: self._embed_url.value or "",
                  self._embed_url)
        self._reg("g", "embed_model", lambda: self._embed_model.value or "",
                  self._embed_model)
        self._widgets["embed_api_key"] = self._embed_key
        embed = self._card("嵌入接口（语义检索 / 语义查重）", [
            hint("可选功能：不填则不做语义检索，其余功能不受影响。"),
            # 嵌入开关（2026-11-28）：服务商维护/关机时临时关掉，不再发嵌入请求、不再弹失败提醒
            self._sw("g", "embed_enabled", "启用嵌入模型",
                     g("embed_enabled", "1") == "1",
                     "服务商维护/关机时可临时关掉；关掉后语义检索/语义查重暂停，恢复后重新打开即可"),
            T.field_group(self._embed_url, "接口地址"),
            T.field_group(self._embed_key, "API Key",
                          "已保存则留空（留空 = 不修改）"),
            T.field_group(ft.Row([
                ft.Container(self._embed_model, expand=True),
                ft.IconButton(ft.Icons.CLOUD_DOWNLOAD, tooltip="获取模型列表",
                              on_click=self._fetch_embed),
            ], spacing=4), "模型名"),
            ft.Row([
                T.tonal("测试连接", on_click=self._test_embed),
                ft.Text("（三项需同时填写才生效）", size=11, color=T.muted()),
            ], spacing=T.GAP_S),
            self._embed_result,
        ])

        # ---- 自动备份 ----
        backup = self._card("自动备份（跟随本机）", [
            self._sw("a", "auto_backup", "启用定时自动备份",
                     bool(self._a("auto_backup", True))),
            self._num("a", "backup_interval_min", "备份间隔（分钟）",
                      int(self._a("backup_interval_min", 10) or 10), 1, 240),
            self._num("a", "backup_keep", "保留最近备份数",
                      int(self._a("backup_keep", 10) or 10), 1, 100),
        ])

        # ---- 电源（桌面专属） ----
        power = self._card("电源（仅电脑端生效）", [
            hint("手机系统自行管理休眠，这里只影响电脑版；配置随全量备份同步。"),
            self._dd("g", "keep_awake", "阻止电脑睡眠",
                     g("keep_awake", "1"),
                     [("0", "关闭"), ("1", "应用运行期间"),
                      ("2", "仅自动模式运行时")]),
            self._sw("g", "keep_awake_display", "同时保持屏幕常亮",
                     g("keep_awake_display", "0") == "1",
                     "笔记本更耗电，一般不用开"),
        ])

        # ---- 关于与更新（手机版专属；桌面预览下按钮提示不可用） ----
        # 2026-11-16 起引用 update_ui.update_card（「我的」页顶部同款卡片），
        # 避免两处实现漂移；检查结果由 manual_check 的 toast/弹窗反馈。
        from update_ui import update_card as _update_card_widget
        self._update_card = _update_card_widget(self.page, self.session)
        update_card = self._update_card

        # ---- 任务模板入口（整行可点） ----
        tpl_row = T.card(T.nav_tile(
            ft.Icons.DESCRIPTION, "任务模板",
            "16 个任务提示词已独立成页，在「我的 → 任务模板」编辑",
            on_click=(lambda e: self.on_open_templates(""))
            if self.on_open_templates else None), padding=0)

        head = T.back_head(
            "设置", lambda: (self.on_back() if self.on_back else None))

        # 分组归堆：15 张卡平铺时找一项要滑很久，按用途分成六段。
        groups = [
            ("生成上下文", [inject, mem]),
            ("稳定性", [est, anti, cont]),
            ("草稿自检", [draft] + stage_cards),
            ("文风", [deai, style]),
            ("接口", [embed]),
            ("本机与备份", [backup, power]),
            ("关于", [update_card, tpl_row]),
        ]
        items = []
        for gname, cards in groups:
            items.append(T.section(gname))
            items.extend(cards)
        # 尾部留白：不留的话滚到底时最后一张卡紧贴固定保存栏，像被裁掉了。
        items.append(ft.Container(height=T.GAP_L))

        scroll_col = ft.Column(items, scroll=ft.ScrollMode.AUTO, expand=True,
                               spacing=0,
                               horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        # 保存按钮固定在底部：设置页最长的地方有二十屏，滚到底才能保存
        # 等于逼用户记住「先改完再翻到底」。改的是全量覆盖式保存，随时点都安全。
        save_bar = ft.Container(
            T.primary("保存设置", on_click=self._save, icon=ft.Icons.SAVE,
                      expand=True),
            padding=ft.Padding(left=T.GAP_L, right=T.GAP_L,
                               top=T.GAP_S, bottom=T.GAP_S),
            bgcolor=T.bg(),
            border=ft.Border.only(top=ft.BorderSide(1, T.line())),
        )
        return ft.Container(
            ft.Column([head, scroll_col, save_bar], expand=True, spacing=0,
                      horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            padding=ft.Padding(left=T.GAP_L, right=T.GAP_L,
                               top=T.GAP_S + 2, bottom=0),
            expand=True)
