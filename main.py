# -*- coding: utf-8 -*-
"""关键词自动回复插件

在 WebUI「插件 → 关键词回复 → 配置」里填写规则，格式：

    /1=>你好呀
    /菜单=>可用指令：\\n/1 打招呼

命中的消息直接回复预设内容，默认不再交给大模型处理。
"""

import re
import time

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import At, Plain, Reply
from astrbot.api.star import Context, Star

# 支持这几种分隔符，用户用中文输入法打错了也能识别
SEPARATORS = ("=>", "＝>", "=>", "==>", "->", "→")


def parse_rule(raw: str):
    """把一行配置拆成 (触发词, 回复内容)。拆不出来返回 None。"""
    if not isinstance(raw, str):
        return None
    line = raw.strip()
    if not line or line.startswith("#"):
        return None

    for sep in SEPARATORS:
        if sep in line:
            key, _, reply = line.partition(sep)
            key = key.strip()
            if not key:
                return None
            # 允许用户用 \n 表示换行（配置框里没法直接敲回车）
            reply = reply.replace("\\n", "\n").strip()
            return key, reply

    return None


class KeywordReplyPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._cooldown: dict = {}

    # ---------- 配置读取 ----------

    def _cfg(self, key, default=None):
        """AstrBotConfig 本质是 dict，这里统一做一层兜底。"""
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _load_rules(self):
        raw_rules = self._cfg("rules", [])
        rules = []
        if isinstance(raw_rules, str):
            raw_rules = raw_rules.split("\n")

        for item in raw_rules:
            parsed = parse_rule(item)
            if parsed:
                rules.append(parsed)
            elif isinstance(item, str) and item.strip():
                logger.warning(f"[关键词回复] 规则格式不对，已跳过：{item!r}")

        return rules

    # ---------- 匹配 ----------

    @staticmethod
    def _candidates(text: str):
        """同时尝试原文和去掉唤醒前缀后的文本，避免前缀设置不同导致匹配不上。"""
        text = (text or "").strip()
        if not text:
            return []
        forms = [text]
        stripped = re.sub(r"^[/!！／]+", "", text).strip()
        if stripped and stripped != text:
            forms.append(stripped)
        return forms

    def _match_one(self, text: str, key: str, mode: str, ignore_case: bool) -> bool:
        if mode == "regex":
            flags = re.IGNORECASE if ignore_case else 0
            try:
                return re.search(key, text, flags) is not None
            except re.error as exc:
                logger.warning(f"[关键词回复] 正则写错了 {key!r}：{exc}")
                return False

        a, b = (text.lower(), key.lower()) if ignore_case else (text, key)
        if mode == "prefix":
            return a.startswith(b)
        if mode == "contains":
            return b in a
        return a == b  # exact

    def _find_reply(self, text: str, rules, mode: str, ignore_case: bool):
        for key, reply in rules:
            for form in self._candidates(text):
                if self._match_one(form, key, mode, ignore_case):
                    return reply
        return None

    # ---------- 冷却 ----------

    def _in_cooldown(self, umo: str, sender: str, seconds: int) -> bool:
        if seconds <= 0:
            return False
        now = time.time()
        cache_key = f"{umo}|{sender}"
        last = self._cooldown.get(cache_key, 0)
        if now - last < seconds:
            return True
        self._cooldown[cache_key] = now
        # 顺手清理过期记录，防止长期运行后字典膨胀
        if len(self._cooldown) > 2000:
            alive = {k: v for k, v in self._cooldown.items() if now - v < seconds}
            self._cooldown = alive
        return False

    # ---------- 事件处理 ----------

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_all_message(self, event: AstrMessageEvent):
        if not self._cfg("enabled", True):
            return

        text = (event.message_str or "").strip()
        if not text:
            return

        rules = self._load_rules()
        if not rules:
            return

        mode = self._cfg("match_mode", "exact")
        ignore_case = bool(self._cfg("ignore_case", True))

        if self._cfg("debug_log", False):
            logger.info(f"[关键词回复] 收到：{text!r}，规则 {len(rules)} 条，模式 {mode}")

        reply = self._find_reply(text, rules, mode, ignore_case)
        if reply is None:
            return

        cooldown = int(self._cfg("cooldown", 0) or 0)
        if self._in_cooldown(event.unified_msg_origin, event.get_sender_id(), cooldown):
            if self._cfg("debug_log", False):
                logger.info("[关键词回复] 命中但处于冷却中，已跳过")
            return

        if self._cfg("stop_propagation", True):
            event.stop_event()  # 命中后不再交给后面的 AI 处理

        target = self._cfg("reply_target", "plain")
        if target == "at_sender":
            yield event.chain_result([At(qq=event.get_sender_id()), Plain(" " + reply)])
        elif target == "quote":
            yield event.chain_result([Reply(id=event.message_obj.message_id), Plain(reply)])
        else:
            yield event.plain_result(reply)

    async def terminate(self):
        self._cooldown.clear()
        logger.info("[关键词回复] 插件已卸载")
