"""Focused tests for BiDi formatting in app.py's outbound messages."""

import ast
import __future__
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
APP_SOURCE = APP_PATH.read_text(encoding="utf-8")


def _load_function(name: str, namespace: dict) -> object:
    tree = ast.parse(APP_SOURCE, filename=str(APP_PATH))
    function = next(
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )
    module = ast.Module(body=[function], type_ignores=[])
    exec(
        compile(
            module,
            str(APP_PATH),
            "exec",
            flags=__future__.annotations.compiler_flag,
        ),
        namespace,
    )
    return namespace[name]


class AppBiDiTests(unittest.TestCase):
    def test_send_long_sanitizes_text_before_sending(self) -> None:
        formatted_inputs = []
        sent = []

        def format_bidi_arabic(text: str) -> str:
            formatted_inputs.append(text)
            return f"formatted:{text}"

        bot = SimpleNamespace(send_message=lambda *args, **kwargs: sent.append((args, kwargs)))
        send_long = _load_function(
            "send_long",
            {
                "deals": SimpleNamespace(format_bidi_arabic=format_bidi_arabic),
                "time": SimpleNamespace(sleep=lambda _: None),
                "TELEGRAM_MSG_LIMIT": 3900,
            },
        )

        send_long(bot, "chat", "  hello  ")

        self.assertEqual(formatted_inputs, ["hello"])
        self.assertEqual(sent[0][0][1], "formatted:hello")

    def test_publish_cards_sanitizes_card_text(self) -> None:
        messages = []

        class FakeDB:
            def save_item(self, *args):
                return 1

            def mark_seen(self, *args):
                pass

        bot = SimpleNamespace(
            send_message=lambda chat_id, text, **kwargs: messages.append(text)
        )
        publish_cards = _load_function(
            "publish_cards",
            {
                "deals": SimpleNamespace(
                    format_bidi_arabic=lambda text: f"formatted:{text}"
                ),
                "_target_chat": lambda db, trigger: "chat",
                "_card_keyboard": lambda item_id: None,
                "time": SimpleNamespace(sleep=lambda _: None),
                "log": SimpleNamespace(error=lambda *args: None),
            },
        )

        publish_cards(
            bot,
            FakeDB(),
            [{"kind": "test", "title": "Title", "summary": "Summary", "url": "https://example.com"}],
            "Badge",
        )

        self.assertEqual(
            messages,
            ["formatted:Badge\n\n📌 Title\nSummary\n🔗 https://example.com"],
        )

    def test_prompts_request_multiline_mixed_language_output(self) -> None:
        self.assertIn("اسم المستودع بالإنجليزية في سطر وحده", APP_SOURCE)
        self.assertIn("لكل منتج اكتب الاسم بالإنجليزية", APP_SOURCE)
        self.assertIn("ثم شرحاً عملياً بالعربية في السطر التالي", APP_SOURCE)
        self.assertIn("العنوان بالإنجليزية في سطر مستقل", APP_SOURCE)
        self.assertIn("رقم CVE وحده في سطر مستقل", APP_SOURCE)
        self.assertTrue(APP_SOURCE.rstrip().endswith('if __name__ == "__main__":\n    main()'))

    def test_auto_tag_requires_github_host(self) -> None:
        auto_tag = _load_function(
            "_auto_tag",
            {"re": re, "urlparse": urlparse},
        )

        self.assertEqual(auto_tag("https://github.com/owner/repo"), "#أداة")
        self.assertEqual(auto_tag("https://example.com/github.com/owner/repo"), "#رابط")
        self.assertEqual(auto_tag("https://github.com.evil/owner/repo"), "#رابط")


if __name__ == "__main__":
    unittest.main()
