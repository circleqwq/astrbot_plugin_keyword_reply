# -*- coding: utf-8 -*-
"""关键词自动回复插件。

在 WebUI「插件 → 关键词回复 → 配置」里填写规则，格式：

    /1=>你好呀
    /菜单=>可用指令：\n/1 打招呼

命中的消息直接回复预设内容，默认不再交给后续处理器。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Pattern, Sequence

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import At, Plain, Reply
from astrbot.api.star import Context, Star

# 按“最长优先、同位置最先出现优先”匹配分隔符。
SEPARATORS = ("==>", "=>", "＝>", "＝＞", "->", "－>", "→")
_SEPARATOR_RE = re.compile(
    "|".join(re.escape(sep) for sep in sorted(set(SEPARATORS), key=len, reverse=True))
)

# 仅在拿不到 AstrBot 配置时兜底，正常情况下以 AstrBot 的 wake_prefix 为准。
_DEFAULT_WAKE_PREFIXES = ("/", "!", "！", "／")
_MATCH_MODES = frozenset({"exact", "prefix", "contains", "regex"})
_REPLY_TARGETS = frozenset({"plain", "quote", "at_sender"})
_COOLDOWN_MAX_ENTRIES = 2000

# 依据 AstrBot v4.16 适配器实现整理的已确认支持范围；其他平台自动降级为普通回复。
_REPLY_SUPPORTED_PLATFORMS = frozenset({"aiocqhttp", "discord", "telegram", "satori"})
_AT_SUPPORTED_PLATFORMS = frozenset(
    {"aiocqhttp", "discord", "lark", "satori", "wecom_ai_bot"}
)


@dataclass(frozen=True)
class _Rule:
    key: str
    reply: str
    regex: Optional[Pattern] = None


def _decode_reply(raw: str) -> str:
    """解析回复中的转义：\\n -> 换行，\\\\ -> 单个反斜杠。"""
    out = []
    i = 0
    while i < len(raw):
        if raw[i] == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
        out.append(raw[i])
        i += 1
    return "".join(out)


def parse_rule(raw: str):
    """把一行配置拆成 (触发词, 回复内容)。无效规则返回 None。"""
    if not isinstance(raw, str):
        return None
    line = raw.strip()
    if not line or line.startswith("#"):
        return None

    match = _SEPARATOR_RE.search(line)
    if match is None:
        return None

    key = line[: match.start()].strip()
    raw_reply = line[match.end() :].strip()
    if not key or not raw_reply:
        return None

    reply = _decode_reply(raw_reply)
    if not reply.strip():
        return None
    return key, reply


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on", "开", "是"}:
            return True
        if normalized in {"0", "false", "no", "off", "关", "否"}:
            return False
    return default


def _cooldown_seconds(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, seconds)


def _strip_one_wake_prefix(text: str, wake_prefixes: Sequence[str]) -> str:
    for prefix in wake_prefixes:
        if prefix and text.startswith(prefix):
            return text[len(prefix) :].strip()
    return text


def _normalize_forms(text: str, wake_prefixes: Sequence[str]) -> tuple[str, ...]:
    """返回原文，以及去掉一个已配置唤醒前缀后的形式。"""
    if not isinstance(text, str):
        return ()
    text = text.strip()
    if not text:
        return ()

    forms = [text]
    stripped = _strip_one_wake_prefix(text, wake_prefixes)
    if stripped and stripped not in forms:
        forms.append(stripped)
    return tuple(forms)


class KeywordReplyPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig, *, register_views=True):
        super().__init__(context)
        self.config = config
        if register_views and hasattr(context, "register_web_api"):
            for route, handler, methods in (
                ("rules", self.page_rules, ["GET"]),
                ("settings", self.page_save, ["POST"]),
                ("preview", self.page_preview, ["POST"]),
            ):
                context.register_web_api(
                    f"/astrbot_plugin_keyword_reply/{route}", handler, methods,
                    "关键词回复管理",
                )
        self._cooldown: dict[str, float] = {}
        self._rule_signature = None
        self._cached_rules: tuple[_Rule, ...] = ()
        self._cached_mode = "exact"
        self._cached_ignore_case = True
        self._warned_fallbacks: set[tuple[str, str]] = set()

    def _page_settings(self):
        defaults = {
            "enabled": True, "rules": [], "match_mode": "exact",
            "ignore_case": True, "reply_target": "plain", "cooldown": 0,
            "stop_propagation": True, "debug_log": False,
        }
        return {key: self._cfg(key, value) for key, value in defaults.items()}

    async def page_rules(self):
        from astrbot.api.web import json_response
        return json_response({"settings": self._page_settings()})

    async def page_save(self):
        from astrbot.api.web import error_response, json_response, request
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("配置格式错误", status_code=400)
        settings = payload.get("settings")
        if not self._valid_page_settings(settings):
            return error_response("配置格式错误", status_code=400)
        if payload.get("previous") != self._page_settings():
            return error_response("配置已变更，请重新加载后再保存", status_code=409)
        old = self._page_settings()
        try:
            for key, value in settings.items():
                self.config[key] = value
            self.config.save_config()
        except Exception:
            for key, value in old.items():
                self.config[key] = value
            logger.error("[关键词回复] 保存配置失败")
            return error_response("保存失败，请检查日志", status_code=500)
        return json_response({"settings": self._page_settings()})

    @staticmethod
    def _valid_page_settings(settings):
        if not isinstance(settings, dict):
            return False
        bool_keys = ("enabled", "ignore_case", "stop_propagation", "debug_log")
        keys = set(bool_keys) | {"rules", "match_mode", "reply_target", "cooldown"}
        return (
            set(settings) == keys
            and all(isinstance(settings[key], bool) for key in bool_keys)
            and isinstance(settings["rules"], list)
            and all(isinstance(rule, str) for rule in settings["rules"])
            and isinstance(settings["match_mode"], str)
            and settings["match_mode"] in _MATCH_MODES
            and isinstance(settings["reply_target"], str)
            and settings["reply_target"] in _REPLY_TARGETS
            and type(settings["cooldown"]) is int and settings["cooldown"] >= 0
        )

    async def page_preview(self):
        from astrbot.api.web import error_response, json_response, request
        payload = await request.json(default={})
        if not isinstance(payload, dict) or not self._valid_page_settings(payload.get("settings")):
            return error_response("配置格式错误", status_code=400)
        if payload["settings"]["match_mode"] == "regex":
            return error_response("正则预览可能阻塞服务，请使用非正则模式测试", status_code=400)
        if not isinstance(payload.get("text"), str):
            return error_response("请输入测试消息", status_code=400)
        preview = KeywordReplyPlugin(self.context, payload["settings"], register_views=False)
        rules, mode, ignore_case = preview._load_rules()
        prefixes = preview._event_wake_prefixes_for_page()
        reply = preview._find_reply(payload["text"], rules, mode, ignore_case, prefixes)
        return json_response({"matched": reply is not None, "reply": reply})

    def _event_wake_prefixes_for_page(self):
        # 页面测试没有会话，使用默认配置的唤醒前缀。
        try:
            raw = self.context.get_config().get("wake_prefix")
        except Exception:
            raw = None
        if raw is None:
            return _DEFAULT_WAKE_PREFIXES
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple, set)):
            return ()
        return tuple(sorted({p for p in raw if isinstance(p, str) and p}, key=lambda p: (-len(p), p)))

    # ---------- 配置读取 ----------

    def _cfg(self, key, default=None):
        """AstrBotConfig 本质是 dict，这里统一做一层兜底。"""
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _load_rules(self):
        """读取配置并缓存解析结果；配置变更时自动重建。"""
        raw_rules = self._cfg("rules", [])
        invalid_container = False
        if isinstance(raw_rules, str):
            lines = raw_rules.splitlines()
        elif isinstance(raw_rules, (list, tuple)):
            lines = list(raw_rules)
        else:
            lines = []
            invalid_container = raw_rules not in (None, [])

        raw_mode = self._cfg("match_mode", "exact")
        mode = str(raw_mode).strip().lower() if raw_mode is not None else "exact"
        invalid_mode = mode not in _MATCH_MODES
        effective_mode = "exact" if invalid_mode else mode
        ignore_case = _as_bool(self._cfg("ignore_case", True), True)

        signature = (
            tuple(
                item
                if isinstance(item, str)
                else f"<invalid:{type(item).__name__}:{item!r}>"
                for item in lines
            ),
            effective_mode,
            ignore_case,
            invalid_mode,
            invalid_container,
        )
        if signature == self._rule_signature:
            return self._cached_rules, self._cached_mode, self._cached_ignore_case

        if invalid_container:
            logger.warning("[关键词回复] rules 配置不是列表或字符串，已忽略")
        if invalid_mode:
            logger.warning(
                f"[关键词回复] 未知匹配方式 {raw_mode!r}，已回退为完全一致"
            )

        flags = re.IGNORECASE if ignore_case else 0
        compiled_rules: list[_Rule] = []
        for index, item in enumerate(lines, start=1):
            if not isinstance(item, str):
                logger.warning(f"[关键词回复] 第 {index} 条规则不是字符串，已跳过")
                continue

            parsed = parse_rule(item)
            if parsed is None:
                stripped = item.strip()
                if stripped and not stripped.startswith("#"):
                    logger.warning(
                        f"[关键词回复] 第 {index} 条规则格式错误或回复为空，已跳过"
                    )
                continue

            key, reply = parsed
            if effective_mode == "regex":
                try:
                    pattern = re.compile(key, flags)
                except re.error as exc:
                    logger.warning(
                        f"[关键词回复] 第 {index} 条正则无效（{exc}），已跳过"
                    )
                    continue
                compiled_rules.append(_Rule(key=key, reply=reply, regex=pattern))
            else:
                compiled_rules.append(_Rule(key=key, reply=reply))

        self._rule_signature = signature
        self._cached_rules = tuple(compiled_rules)
        self._cached_mode = effective_mode
        self._cached_ignore_case = ignore_case
        return self._cached_rules, self._cached_mode, self._cached_ignore_case

    # ---------- 唤醒前缀与匹配 ----------

    def _event_wake_prefixes(self, event: AstrMessageEvent) -> tuple[str, ...]:
        raw_prefixes = None
        config_found = False
        try:
            umo = getattr(event, "unified_msg_origin", None)
            effective_config = self.context.get_config(umo=umo)
            if effective_config is not None and hasattr(effective_config, "get"):
                config_found = True
                raw_prefixes = effective_config.get("wake_prefix")
        except Exception:
            config_found = False

        prefixes: list[str] = []
        if isinstance(raw_prefixes, str):
            if raw_prefixes:
                prefixes.append(raw_prefixes)
        elif isinstance(raw_prefixes, (list, tuple, set)):
            prefixes.extend(
                item for item in raw_prefixes if isinstance(item, str) and item
            )

        # AstrBot 4.30+ 会记录已消费的前缀；v4.16 没有该字段，因此只作为补充。
        try:
            consumed = event.get_extra("_consumed_wake_prefix")
        except Exception:
            consumed = None
        if isinstance(consumed, str) and consumed:
            prefixes.append(consumed)

        if (not config_found or raw_prefixes is None) and not prefixes:
            prefixes.extend(_DEFAULT_WAKE_PREFIXES)

        return tuple(sorted(set(prefixes), key=lambda item: (-len(item), item)))

    @staticmethod
    def _match_score(
        text_forms: Sequence[str],
        rule: _Rule,
        mode: str,
        ignore_case: bool,
        wake_prefixes: Sequence[str],
    ) -> Optional[int]:
        """返回匹配分数；分数越高代表规则越具体，未命中返回 None。

        exact 和 regex 保持配置顺序优先。prefix/contains 使用最长触发词优先，
        避免“你好”把“你好世界”提前吞掉。
        """
        if mode == "regex":
            return (
                0
                if rule.regex is not None
                and any(rule.regex.search(form) for form in text_forms)
                else None
            )

        key_forms = _normalize_forms(rule.key, wake_prefixes)
        if not key_forms:
            return None

        if ignore_case:
            text_forms = tuple(form.casefold() for form in text_forms)
            key_forms = tuple(form.casefold() for form in key_forms)

        if mode == "prefix":
            scores = [
                len(key)
                for text in text_forms
                for key in key_forms
                if text.startswith(key)
            ]
            return max(scores, default=None)

        if mode == "contains":
            scores = [
                len(key)
                for text in text_forms
                for key in key_forms
                if key in text
            ]
            return max(scores, default=None)

        return (
            0
            if any(text == key for text in text_forms for key in key_forms)
            else None
        )

    @classmethod
    def _match_one(
        cls,
        text_forms: Sequence[str],
        rule: _Rule,
        mode: str,
        ignore_case: bool,
        wake_prefixes: Sequence[str],
    ) -> bool:
        return (
            cls._match_score(text_forms, rule, mode, ignore_case, wake_prefixes)
            is not None
        )

    def _find_reply(
        self,
        text: str,
        rules: Iterable[_Rule],
        mode: str,
        ignore_case: bool,
        wake_prefixes: Sequence[str],
    ):
        text_forms = _normalize_forms(text, wake_prefixes)
        if not text_forms:
            return None

        best_reply = None
        best_score = None
        for rule in rules:
            score = self._match_score(
                text_forms, rule, mode, ignore_case, wake_prefixes
            )
            if score is None:
                continue

            # exact/regex 的 score 恒为 0，因此自然保持配置顺序。
            if best_score is None or score > best_score:
                best_score = score
                best_reply = rule.reply
                if mode in {"exact", "regex"}:
                    break
        return best_reply

    # ---------- 冷却 ----------

    def _trim_cooldown(self, now: float, seconds: int) -> None:
        """清理过期记录，并把缓存硬限制在固定大小内。"""
        if len(self._cooldown) <= _COOLDOWN_MAX_ENTRIES:
            return

        cutoff = now - seconds
        active = [
            (key, value)
            for key, value in self._cooldown.items()
            if value > cutoff
        ]
        if len(active) > _COOLDOWN_MAX_ENTRIES:
            # 保留最近的记录，避免高并发时缓存无界增长。
            active.sort(key=lambda item: item[1], reverse=True)
            active = active[:_COOLDOWN_MAX_ENTRIES]
        self._cooldown = dict(active)

    def _in_cooldown(self, umo: str, sender: str, seconds: int) -> bool:
        if seconds <= 0:
            if self._cooldown:
                self._cooldown.clear()
            return False

        now = time.monotonic()
        cache_key = f"{umo}|{sender}"
        last = self._cooldown.get(cache_key)
        if last is not None and now - last < seconds:
            return True

        self._cooldown[cache_key] = now
        self._trim_cooldown(now, seconds)
        return False

    # ---------- 回复方式 ----------

    @staticmethod
    def _platform_name(event: AstrMessageEvent) -> str:
        try:
            return str(event.get_platform_name() or "").strip().lower()
        except Exception:
            return ""

    def _warn_target_fallback(self, platform: str, target: str) -> None:
        marker = (platform or "unknown", target)
        if marker in self._warned_fallbacks:
            return
        self._warned_fallbacks.add(marker)
        logger.warning(
            f"[关键词回复] 平台 {platform or 'unknown'} 不支持 {target!r} 回复，已自动降级为普通回复"
        )

    def _resolve_reply_target(self, event: AstrMessageEvent, target) -> str:
        normalized = str(target or "plain").strip().lower()
        if normalized not in _REPLY_TARGETS:
            self._warn_target_fallback(self._platform_name(event), normalized)
            return "plain"
        if normalized == "plain":
            return "plain"

        platform = self._platform_name(event)
        if normalized == "quote":
            message_id = getattr(getattr(event, "message_obj", None), "message_id", None)
            if platform in _REPLY_SUPPORTED_PLATFORMS and message_id not in (None, ""):
                return "quote"
            self._warn_target_fallback(platform, "quote")
            return "plain"

        sender_id = event.get_sender_id()
        if platform in _AT_SUPPORTED_PLATFORMS and sender_id not in (None, ""):
            return "at_sender"
        self._warn_target_fallback(platform, "at_sender")
        return "plain"

    # ---------- 事件处理 ----------

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_all_message(self, event: AstrMessageEvent):
        if not _as_bool(self._cfg("enabled", True), True):
            return

        text = (event.message_str or "").strip()
        if not text:
            return

        rules, mode, ignore_case = self._load_rules()
        if not rules:
            return

        wake_prefixes = self._event_wake_prefixes(event)
        debug_log = _as_bool(self._cfg("debug_log", False), False)
        if debug_log:
            logger.info(
                f"[关键词回复] 收到：{text!r}，规则 {len(rules)} 条，模式 {mode}"
            )

        reply = self._find_reply(text, rules, mode, ignore_case, wake_prefixes)
        if reply is None:
            if debug_log:
                logger.info("[关键词回复] 未命中任何规则")
            return

        cooldown = _cooldown_seconds(self._cfg("cooldown", 0))
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        sender_id = event.get_sender_id()
        sender = "" if sender_id is None else str(sender_id)
        if self._in_cooldown(umo, sender, cooldown):
            if debug_log:
                logger.info("[关键词回复] 命中但处于冷却中，已跳过")
            return

        if _as_bool(self._cfg("stop_propagation", True), True):
            event.stop_event()

        target = self._resolve_reply_target(event, self._cfg("reply_target", "plain"))
        if target == "at_sender":
            yield event.chain_result([At(qq=sender_id), Plain(" " + reply)])
        elif target == "quote":
            message_id = event.message_obj.message_id
            yield event.chain_result([Reply(id=message_id), Plain(reply)])
        else:
            yield event.plain_result(reply)

    async def terminate(self):
        self._cooldown.clear()
        self._rule_signature = None
        self._cached_rules = ()
        self._warned_fallbacks.clear()
        logger.info("[关键词回复] 插件已卸载")
