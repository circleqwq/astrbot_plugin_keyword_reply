# -*- coding: utf-8 -*-
"""关键词回复插件的标准库单元测试。"""

import asyncio
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class FakeLogger:
    def __init__(self):
        self.warnings = []
        self.infos = []

    def warning(self, message):
        self.warnings.append(str(message))

    def info(self, message):
        self.infos.append(str(message))


logger = FakeLogger()


class Plain:
    def __init__(self, text):
        self.text = text

    def __repr__(self):
        return f"Plain({self.text!r})"


class At:
    def __init__(self, qq=None, name=""):
        self.qq = qq
        self.name = name

    def __repr__(self):
        return f"At(qq={self.qq!r}, name={self.name!r})"


class Reply:
    def __init__(self, id=None, **kwargs):
        self.id = id

    def __repr__(self):
        return f"Reply(id={self.id!r})"


def _install_astrbot_stubs():
    astrbot = types.ModuleType("astrbot")
    astrbot.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.AstrBotConfig = dict
    api.logger = logger

    event_mod = types.ModuleType("astrbot.api.event")

    class EventMessageType:
        ALL = "ALL"

    class _Filter:
        @staticmethod
        def event_message_type(_event_type):
            return lambda func: func

    _Filter.EventMessageType = EventMessageType
    event_mod.AstrMessageEvent = object
    event_mod.filter = _Filter()

    components = types.ModuleType("astrbot.api.message_components")
    components.Plain = Plain
    components.At = At
    components.Reply = Reply

    class Star:
        def __init__(self, context=None):
            self.context = context

    star = types.ModuleType("astrbot.api.star")
    star.Context = object
    star.Star = Star

    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = event_mod
    sys.modules["astrbot.api.message_components"] = components
    sys.modules["astrbot.api.star"] = star


_install_astrbot_stubs()
import main as plugin_main  # noqa: E402


class DummyContext:
    def __init__(self, wake_prefix=("/",)):
        self.effective_config = {"wake_prefix": list(wake_prefix)}
        self.raise_on_get = False

    def get_config(self, umo=None):
        if self.raise_on_get:
            raise RuntimeError("config unavailable")
        return self.effective_config


class FakeEvent:
    def __init__(
        self,
        text,
        platform="telegram",
        sender="42",
        umo="webchat:FriendMessage:test",
        message_id="msg-1",
        extra=None,
    ):
        self.message_str = text
        self._platform = platform
        self._sender = sender
        self.unified_msg_origin = umo
        self.message_obj = SimpleNamespace(message_id=message_id)
        self._extra = extra or {}
        self.stopped = False

    def get_platform_name(self):
        return self._platform

    def get_sender_id(self):
        return self._sender

    def get_extra(self, key=None, default=None):
        if key is None:
            return self._extra
        return self._extra.get(key, default)

    def stop_event(self):
        self.stopped = True

    def plain_result(self, text):
        return ("plain", text)

    def chain_result(self, chain):
        return ("chain", chain)


def make_plugin(config, wake_prefix=("/",), context=None):
    context = context or DummyContext(wake_prefix)
    return plugin_main.KeywordReplyPlugin(context, config)


async def _collect(plugin, event):
    return [item async for item in plugin.on_all_message(event)]


def run_handler(plugin, event):
    return asyncio.run(_collect(plugin, event))


class ParseRuleTests(unittest.TestCase):
    def test_supported_separators(self):
        self.assertEqual(plugin_main.parse_rule("/1=>你好"), ("/1", "你好"))
        self.assertEqual(plugin_main.parse_rule("菜单==>帮助"), ("菜单", "帮助"))
        self.assertEqual(plugin_main.parse_rule("菜单＝＞帮助"), ("菜单", "帮助"))
        self.assertEqual(plugin_main.parse_rule("菜单＝>帮助"), ("菜单", "帮助"))
        self.assertEqual(plugin_main.parse_rule("菜单->帮助"), ("菜单", "帮助"))
        self.assertEqual(plugin_main.parse_rule("菜单－>帮助"), ("菜单", "帮助"))
        self.assertEqual(plugin_main.parse_rule("菜单→帮助"), ("菜单", "帮助"))

    def test_leftmost_separator_wins(self):
        self.assertEqual(plugin_main.parse_rule("a→b=>c"), ("a", "b=>c"))
        self.assertEqual(plugin_main.parse_rule("a=>b→c"), ("a", "b→c"))
        self.assertEqual(plugin_main.parse_rule("a=>b=>c"), ("a", "b=>c"))

    def test_whitespace_is_trimmed(self):
        self.assertEqual(plugin_main.parse_rule("  菜单  ==>  帮助  "), ("菜单", "帮助"))

    def test_invalid_rules_return_none(self):
        for raw in ("", "   ", "# 注释", "没有分隔符", "=>回复", "触发=>", "触发=>   "):
            with self.subTest(raw=raw):
                self.assertIsNone(plugin_main.parse_rule(raw))
        self.assertIsNone(plugin_main.parse_rule(None))
        self.assertIsNone(plugin_main.parse_rule(123))

    def test_reply_escape_sequences(self):
        self.assertEqual(
            plugin_main.parse_rule(r"通知=>第一行\n第二行"),
            ("通知", "第一行\n第二行"),
        )
        self.assertEqual(
            plugin_main.parse_rule(r"通知=>字面量\\n"),
            ("通知", "字面量\\n"),
        )
        self.assertEqual(
            plugin_main.parse_rule(r"路径=>C:\\temp"),
            ("路径", "C:\\temp"),
        )
        self.assertIsNone(plugin_main.parse_rule(r"通知=>\n"))


class MatchingTests(unittest.TestCase):
    def setUp(self):
        logger.warnings.clear()
        logger.infos.clear()

    def _rules(self, plugin):
        rules, mode, ignore_case = plugin._load_rules()
        return rules, mode, ignore_case

    def test_exact_symmetric_wake_prefix_normalization(self):
        plugin = make_plugin({"rules": ["/1=>带斜杠规则"], "match_mode": "exact"})
        rules, mode, ignore_case = self._rules(plugin)
        prefixes = ("/",)
        self.assertEqual(plugin._find_reply("1", rules, mode, ignore_case, prefixes), "带斜杠规则")
        self.assertEqual(plugin._find_reply("/1", rules, mode, ignore_case, prefixes), "带斜杠规则")

        plugin2 = make_plugin({"rules": ["1=>不带斜杠规则"], "match_mode": "exact"})
        rules2, mode2, ignore_case2 = self._rules(plugin2)
        self.assertEqual(plugin2._find_reply("/1", rules2, mode2, ignore_case2, prefixes), "不带斜杠规则")
        self.assertEqual(plugin2._find_reply("1", rules2, mode2, ignore_case2, prefixes), "不带斜杠规则")

    def test_event_wake_prefixes_come_from_astrbot_config(self):
        context = DummyContext(wake_prefix=("!", "!!"))
        plugin = make_plugin({"rules": ["!!go=>ok"]}, context=context)
        event = FakeEvent("!!go")
        self.assertEqual(plugin._event_wake_prefixes(event), ("!!", "!"))
        rules, mode, ignore_case = self._rules(plugin)
        self.assertEqual(
            plugin._find_reply("go", rules, mode, ignore_case, plugin._event_wake_prefixes(event)),
            "ok",
        )

    def test_event_wake_prefixes_fallback_and_extra(self):
        context = DummyContext()
        context.raise_on_get = True
        plugin = make_plugin({"rules": ["/1=>ok"]}, context=context)
        self.assertEqual(plugin._event_wake_prefixes(FakeEvent("1")), ("!", "/", "！", "／"))

        context2 = DummyContext(wake_prefix=())
        plugin2 = make_plugin({"rules": ["!1=>ok"]}, context=context2)
        event = FakeEvent("1", extra={"_consumed_wake_prefix": "!"})
        self.assertEqual(plugin2._event_wake_prefixes(event), ("!",))
        rules, mode, ignore_case = self._rules(plugin2)
        self.assertEqual(plugin2._find_reply("1", rules, mode, ignore_case, ("!",)), "ok")

    def test_prefix_mode(self):
        plugin = make_plugin({"rules": ["/菜单=>菜单帮助"], "match_mode": "prefix"})
        rules, mode, ignore_case = self._rules(plugin)
        prefixes = ("/",)
        self.assertEqual(plugin._find_reply("菜单帮助", rules, mode, ignore_case, prefixes), "菜单帮助")
        self.assertEqual(plugin._find_reply("/菜单帮助", rules, mode, ignore_case, prefixes), "菜单帮助")
        self.assertIsNone(plugin._find_reply("帮助菜单", rules, mode, ignore_case, prefixes))

    def test_contains_mode(self):
        plugin = make_plugin({"rules": ["/帮助=>需要帮助吗"], "match_mode": "contains"})
        rules, mode, ignore_case = self._rules(plugin)
        prefixes = ("/",)
        self.assertEqual(plugin._find_reply("请给我帮助", rules, mode, ignore_case, prefixes), "需要帮助吗")
        self.assertEqual(plugin._find_reply("/帮助", rules, mode, ignore_case, prefixes), "需要帮助吗")
        self.assertIsNone(plugin._find_reply("帮", rules, mode, ignore_case, prefixes))

    def test_longest_prefix_and_contains_match_wins(self):
        prefix = make_plugin(
            {
                "rules": ["你好=>short", "你好世界=>long"],
                "match_mode": "prefix",
            }
        )
        rules, mode, ignore_case = self._rules(prefix)
        self.assertEqual(
            prefix._find_reply("你好世界呀", rules, mode, ignore_case, ()),
            "long",
        )

        contains = make_plugin(
            {
                "rules": ["天气=>short", "今天的天气=>long"],
                "match_mode": "contains",
            }
        )
        rules, mode, ignore_case = self._rules(contains)
        self.assertEqual(
            contains._find_reply(
                "请问今天的天气如何", rules, mode, ignore_case, ()
            ),
            "long",
        )

    def test_ignore_case_uses_casefold(self):
        plugin = make_plugin({"rules": ["Straße=>ok"], "match_mode": "exact", "ignore_case": True})
        rules, mode, ignore_case = self._rules(plugin)
        self.assertEqual(plugin._find_reply("STRASSE", rules, mode, ignore_case, ()), "ok")

        plugin_ci = make_plugin({"rules": ["Straße=>ok"], "match_mode": "exact", "ignore_case": False})
        rules_ci, mode_ci, ignore_ci = self._rules(plugin_ci)
        self.assertIsNone(plugin_ci._find_reply("STRASSE", rules_ci, mode_ci, ignore_ci, ()))

    def test_regex_matches_processed_text(self):
        plugin = make_plugin({"rules": ["^1$=>one"], "match_mode": "regex"})
        rules, mode, ignore_case = self._rules(plugin)
        self.assertEqual(plugin._find_reply("1", rules, mode, ignore_case, ("/",)), "one")

        plugin_slash = make_plugin({"rules": ["^/1$=>slash"], "match_mode": "regex"})
        rules2, mode2, ignore_case2 = self._rules(plugin_slash)
        self.assertIsNone(plugin_slash._find_reply("1", rules2, mode2, ignore_case2, ("/",)))

    def test_regex_ignore_case(self):
        plugin = make_plugin({"rules": ["^hello$=>hi"], "match_mode": "regex", "ignore_case": True})
        rules, mode, ignore_case = self._rules(plugin)
        self.assertEqual(plugin._find_reply("HELLO", rules, mode, ignore_case, ()), "hi")


class RuleCacheTests(unittest.TestCase):
    def setUp(self):
        logger.warnings.clear()
        logger.infos.clear()

    def test_cache_and_config_reload(self):
        plugin = make_plugin({"rules": ["/1=>a", "bad line", "x=>"]})
        rules1, mode1, ignore1 = plugin._load_rules()
        self.assertEqual(len(rules1), 1)
        self.assertEqual(len(logger.warnings), 2)
        rules2, _, _ = plugin._load_rules()
        self.assertIs(rules1, rules2)
        self.assertEqual(len(logger.warnings), 2)

        plugin.config["rules"] = ["/2=>b"]
        rules3, _, _ = plugin._load_rules()
        self.assertEqual(len(rules3), 1)
        self.assertEqual(rules3[0].reply, "b")
        self.assertNotEqual(rules1, rules3)

    def test_invalid_regex_is_skipped_once(self):
        plugin = make_plugin({"rules": ["(unclosed=>bad", "^ok$=>good"], "match_mode": "regex"})
        rules1, _, _ = plugin._load_rules()
        self.assertEqual(len(rules1), 1)
        self.assertEqual(rules1[0].reply, "good")
        self.assertEqual(len(logger.warnings), 1)
        plugin._load_rules()
        self.assertEqual(len(logger.warnings), 1)

    def test_invalid_mode_falls_back_to_exact(self):
        plugin = make_plugin({"rules": ["a=>b"], "match_mode": "fuzzy"})
        rules, mode, _ = plugin._load_rules()
        self.assertEqual(mode, "exact")
        self.assertEqual(len(rules), 1)
        self.assertTrue(any("未知匹配方式" in item for item in logger.warnings))

    def test_invalid_config_types_do_not_crash(self):
        plugin = make_plugin({"rules": 123, "match_mode": None, "ignore_case": "false"})
        rules, mode, ignore_case = plugin._load_rules()
        self.assertEqual(rules, ())
        self.assertEqual(mode, "exact")
        self.assertFalse(ignore_case)
        self.assertEqual(plugin_main._cooldown_seconds("oops"), 0)
        self.assertEqual(plugin_main._cooldown_seconds(-5), 0)
        self.assertEqual(plugin_main._cooldown_seconds("8"), 8)

    def test_non_string_rule_item_is_skipped(self):
        plugin = make_plugin({"rules": [123, "/1=>ok"]})
        rules, _, _ = plugin._load_rules()
        self.assertEqual(len(rules), 1)
        self.assertTrue(any("不是字符串" in item for item in logger.warnings))


class PageSettingsTests(unittest.TestCase):
    def test_settings_roundtrip_and_validation(self):
        plugin = make_plugin({"rules": ["你好=>你好呀"]})
        settings = plugin._page_settings()
        self.assertTrue(plugin._valid_page_settings(settings))
        self.assertEqual(settings["rules"], ["你好=>你好呀"])
        for key, value in (("cooldown", -1), ("cooldown", True),
                           ("match_mode", "unknown"), ("rules", [123]),
                           ("enabled", "true")):
            with self.subTest(key=key, value=value):
                self.assertFalse(plugin._valid_page_settings({**settings, key: value}))

    def test_preview_instance_does_not_register_routes(self):
        context = DummyContext()
        context.register_web_api = lambda *args: self.fail("unexpected registration")
        plugin = plugin_main.KeywordReplyPlugin(
            context, {"rules": ["你好=>好"]}, register_views=False
        )
        rules, mode, ignore_case = plugin._load_rules()
        self.assertEqual(plugin._find_reply("你好", rules, mode, ignore_case, ()), "好")


class CooldownTests(unittest.TestCase):
    def test_cooldown_per_umo_and_sender(self):
        plugin = make_plugin({"rules": ["1=>ok"]})
        with patch.object(plugin_main.time, "monotonic", side_effect=[100.0, 101.0, 110.0, 100.0]):
            self.assertFalse(plugin._in_cooldown("u1", "s1", 10))
            self.assertTrue(plugin._in_cooldown("u1", "s1", 10))
            self.assertFalse(plugin._in_cooldown("u1", "s1", 10))
            self.assertFalse(plugin._in_cooldown("u1", "s2", 10))

    def test_zero_cooldown_clears_cache(self):
        plugin = make_plugin({"rules": ["1=>ok"]})
        plugin._cooldown["u|s"] = 123.0
        self.assertFalse(plugin._in_cooldown("u", "s", 0))
        self.assertEqual(plugin._cooldown, {})

    def test_cooldown_cache_has_a_hard_limit(self):
        plugin = make_plugin({"rules": ["1=>ok"]})
        with patch.object(plugin_main.time, "monotonic", return_value=100.0):
            for index in range(plugin_main._COOLDOWN_MAX_ENTRIES + 250):
                plugin._in_cooldown("session", str(index), 3600)
        self.assertLessEqual(
            len(plugin._cooldown), plugin_main._COOLDOWN_MAX_ENTRIES
        )


class EventHandlerTests(unittest.TestCase):
    def setUp(self):
        logger.warnings.clear()
        logger.infos.clear()

    def test_default_plain_reply_stops_propagation(self):
        plugin = make_plugin({"rules": ["/1=>你好"]})
        event = FakeEvent("1", platform="telegram")
        self.assertEqual(run_handler(plugin, event), [("plain", "你好")])
        self.assertTrue(event.stopped)

    def test_stop_propagation_can_be_disabled(self):
        plugin = make_plugin({"rules": ["1=>你好"], "stop_propagation": False})
        event = FakeEvent("1")
        self.assertEqual(run_handler(plugin, event), [("plain", "你好")])
        self.assertFalse(event.stopped)

    def test_disabled_plugin_does_nothing(self):
        plugin = make_plugin({"enabled": False, "rules": ["1=>你好"]})
        event = FakeEvent("1")
        self.assertEqual(run_handler(plugin, event), [])
        self.assertFalse(event.stopped)

    def test_quote_reply_on_supported_platform(self):
        plugin = make_plugin({"rules": ["1=>你好"], "reply_target": "quote"})
        event = FakeEvent("1", platform="telegram", message_id="m-42")
        result = run_handler(plugin, event)
        self.assertEqual(len(result), 1)
        kind, chain = result[0]
        self.assertEqual(kind, "chain")
        self.assertIsInstance(chain[0], Reply)
        self.assertEqual(chain[0].id, "m-42")
        self.assertIsInstance(chain[1], Plain)
        self.assertEqual(chain[1].text, "你好")

    def test_quote_reply_falls_back_once_on_unsupported_platform(self):
        plugin = make_plugin({"rules": ["1=>你好"], "reply_target": "quote"})
        for index in range(2):
            event = FakeEvent("1", platform="wecom", message_id=f"m-{index}")
            self.assertEqual(run_handler(plugin, event), [("plain", "你好")])
        warnings = [item for item in logger.warnings if "quote" in item]
        self.assertEqual(len(warnings), 1)
        self.assertTrue(any("wecom" in item for item in warnings))

    def test_at_sender_on_supported_platform(self):
        plugin = make_plugin({"rules": ["1=>你好"], "reply_target": "at_sender"})
        event = FakeEvent("1", platform="aiocqhttp", sender="10001")
        result = run_handler(plugin, event)
        self.assertEqual(len(result), 1)
        kind, chain = result[0]
        self.assertEqual(kind, "chain")
        self.assertIsInstance(chain[0], At)
        self.assertEqual(chain[0].qq, "10001")
        self.assertIsInstance(chain[1], Plain)
        self.assertEqual(chain[1].text, " 你好")

    def test_at_sender_falls_back_on_unsupported_platform(self):
        plugin = make_plugin({"rules": ["1=>你好"], "reply_target": "at_sender"})
        event = FakeEvent("1", platform="telegram", sender="10001")
        self.assertEqual(run_handler(plugin, event), [("plain", "你好")])
        self.assertTrue(any("at_sender" in item for item in logger.warnings))

    def test_invalid_reply_target_falls_back_to_plain(self):
        plugin = make_plugin({"rules": ["1=>你好"], "reply_target": "telepathy"})
        event = FakeEvent("1", platform="aiocqhttp")
        self.assertEqual(run_handler(plugin, event), [("plain", "你好")])
        self.assertTrue(any("telepathy" in item for item in logger.warnings))

    def test_cooldown_skips_second_reply(self):
        plugin = make_plugin({"rules": ["1=>你好"], "cooldown": 60})

        class FakeClock:
            def __init__(self, values):
                self._values = iter(values)

            def monotonic(self):
                return next(self._values)

        with patch.object(plugin_main, "time", FakeClock([10.0, 20.0, 71.0])):
            first = FakeEvent("1", sender="u1", umo="same")
            second = FakeEvent("1", sender="u1", umo="same")
            third = FakeEvent("1", sender="u1", umo="same")
            self.assertEqual(run_handler(plugin, first), [("plain", "你好")])
            self.assertEqual(run_handler(plugin, second), [])
            self.assertEqual(run_handler(plugin, third), [("plain", "你好")])

    def test_debug_log_does_not_change_result(self):
        plugin = make_plugin({"rules": ["1=>你好"], "debug_log": True})
        event = FakeEvent("1")
        self.assertEqual(run_handler(plugin, event), [("plain", "你好")])
        self.assertTrue(any("收到" in item for item in logger.infos))


if __name__ == "__main__":
    unittest.main()
