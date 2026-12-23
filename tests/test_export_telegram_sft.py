import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scripts.finetune.export_telegram_sft import (
    DEFAULT_SYSTEM_PROMPT,
    build_examples,
    build_examples_multi,
    flatten_text,
    main,
    sanitize_pii,
)

SELF_ID = "userSELF"
OTHER_ID = "userFRIEND"


def msg(
    message_id: int,
    date: str,
    text,
    *,
    sender: str = OTHER_ID,
    name: str = "Аня",
    **extra,
) -> dict:
    raw = {
        "id": message_id,
        "type": "message",
        "date": date,
        "from_id": sender,
        "from": name,
        "text": text,
    }
    raw.update(extra)
    return raw


def self_msg(message_id: int, date: str, text: str, **extra) -> dict:
    return msg(message_id, date, text, sender=SELF_ID, name="Саня", **extra)


def build(raw, **kwargs):
    kwargs.setdefault("self_id", SELF_ID)
    return build_examples(raw, **kwargs)


class DateAndDedupRegressionTests(unittest.TestCase):
    def test_aware_date_is_normalized_to_naive_utc(self):
        from scripts.finetune.export_telegram_sft import parse_date

        parsed = parse_date({"date": "2026-01-01T03:00:00+03:00"})
        self.assertIsNone(parsed.tzinfo)
        self.assertEqual(parsed.hour, 0)

    def test_negative_merge_gap_is_rejected(self):
        from scripts.finetune.export_telegram_sft import build_parser

        with self.assertRaises(SystemExit):
            build_parser().parse_args(["--merge-gap", "-1"])

    def test_no_context_does_not_poison_dedupe(self):
        raw = [
            self_msg(1, "2025-01-01T10:00:00", "Длинный ответ номер один для проверки"),
            msg(2, "2025-01-01T10:01:00", "вопрос от друга"),
            self_msg(3, "2025-01-01T10:02:00", "Длинный ответ номер один для проверки"),
        ]
        result = build(raw, context=1)
        self.assertEqual(len(result.examples), 1)
        self.assertEqual(result.stats["targets"]["no_context"], 1)


class TextExtractionTests(unittest.TestCase):
    def test_flatten_plain_string(self):
        self.assertEqual(flatten_text("привет"), "привет")

    def test_flatten_list_with_dict_parts(self):
        value = [
            "смо",
            {"type": "bold", "text": "три"},
            {"type": "text_link", "text": " ссылку", "href": "https://example.test"},
            {"type": "custom_emoji"},
        ]
        self.assertEqual(flatten_text(value), "смотри ссылку")

    def test_flatten_missing_or_bad_value(self):
        self.assertEqual(flatten_text(None), "")
        self.assertEqual(flatten_text({"text": "x"}), "")

    def test_list_text_builds_completion(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "ну что там по планам на вечер"),
            self_msg(
                2,
                "2025-01-01T10:01:00",
                ["да ", {"type": "bold", "text": "нормально"}, " всё"],
            ),
        ]
        result = build(raw, context=1)
        self.assertEqual(result.examples[0].completion, "да нормально всё")


class FilterTests(unittest.TestCase):
    def test_service_forwarded_media_empty_and_short_are_dropped(self):
        raw = [
            {"id": 1, "type": "service", "date": "2025-01-01T10:00:00"},
            msg(2, "2025-01-01T10:01:00", "пересланный текст", forwarded_from="X"),
            msg(3, "2025-01-01T10:02:00", "подпись к фото", photo="p.jpg"),
            msg(4, "2025-01-01T10:03:00", "", file="voice.ogg"),
            self_msg(5, "2025-01-01T10:04:00", "   "),
            self_msg(6, "2025-01-01T10:05:00", "ок"),
            msg(7, "2025-01-01T10:06:00", "begin the real context here"),
            self_msg(
                8,
                "2025-01-01T10:07:00",
                "вот это уже нормальное сообщение для обучения",
            ),
        ]
        result = build(raw, context=1)
        self.assertEqual(len(result.examples), 1)
        self.assertEqual(result.stats["dropped"]["service"], 1)
        self.assertEqual(result.stats["dropped"]["forwarded"], 1)
        self.assertEqual(result.stats["dropped"]["media"], 2)
        self.assertEqual(result.stats["dropped"]["empty"], 1)
        self.assertEqual(result.stats["targets"]["short"], 1)

    def test_duplicate_targets_are_dropped(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "одно и то же сообщение"),
            self_msg(3, "2025-01-01T10:02:00", "  Одно И то же сообщение "),
            self_msg(4, "2025-01-01T10:03:00", "совсем другое сообщение тут"),
        ]
        result = build(raw, context=1, merge_gap=0)
        self.assertEqual(
            [example.completion for example in result.examples],
            ["одно и то же сообщение", "совсем другое сообщение тут"],
        )
        self.assertEqual(result.stats["targets"]["duplicate"], 1)

    def test_media_message_with_caption_is_dropped(self):
        raw = [
            msg(
                1,
                "2025-01-01T10:00:00",
                "торт на день рождения",
                photo="cake.jpg",
            ),
            self_msg(2, "2025-01-01T10:01:00", "ну это уже нормальный текст"),
        ]
        result = build(raw, context=1)
        self.assertEqual(len(result.examples), 0)
        self.assertEqual(result.stats["dropped"]["media"], 1)
        self.assertEqual(result.stats["targets"]["no_context"], 1)


class PiiTests(unittest.TestCase):
    def test_placeholders_replace_links_usernames_phones_and_ids(self):
        raw = (
            "пиши @some_handle или https://example.test/path, "
            "звони +7 999 123-45-67, id 123456789012"
        )
        cleaned, hits = sanitize_pii(raw)
        self.assertIn("[USERNAME]", cleaned)
        self.assertIn("[LINK]", cleaned)
        self.assertIn("[PHONE]", cleaned)
        self.assertIn("[ID]", cleaned)
        self.assertNotIn("@some_handle", cleaned)
        self.assertNotIn("999", cleaned)
        self.assertNotIn("123456789012", cleaned)
        self.assertEqual(hits["username"], 1)
        self.assertEqual(hits["link"], 1)
        self.assertEqual(hits["phone"], 1)
        self.assertEqual(hits["id"], 1)

    def test_plain_text_is_untouched(self):
        cleaned, hits = sanitize_pii("обычный текст без всего лишнего")
        self.assertEqual(cleaned, "обычный текст без всего лишнего")
        self.assertEqual(dict(hits), {})

    def test_pii_is_applied_to_prompt_and_completion(self):
        raw = [
            msg(
                1,
                "2025-01-01T10:00:00",
                "смотри https://example.test и пиши @friend_name",
            ),
            self_msg(2, "2025-01-01T10:01:00", "зайди на t.me/somechannel позже"),
            self_msg(3, "2025-01-01T10:02:00", "хорошо, договорились на завтра"),
        ]
        result = build(raw, context=2, min_chars=8, merge_gap=0)
        self.assertEqual(result.examples[0].completion, "зайди на [LINK] позже")
        self.assertIn("[USERNAME]", result.examples[1].prompt)


class MergeTests(unittest.TestCase):
    def test_consecutive_self_messages_become_one_target(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "щас подлечу"),
            self_msg(3, "2025-01-01T10:01:30", "ты помнишь где спермобанк"),
        ]
        result = build(raw, context=3)

        self.assertEqual(len(result.examples), 1)
        self.assertEqual(
            result.examples[0].completion,
            "щас подлечу\nты помнишь где спермобанк",
        )
        self.assertEqual(result.stats["targets"]["merged"], 1)

    def test_replies_to_different_messages_are_not_merged(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "Какого цвета?"),
            msg(2, "2025-01-01T10:00:30", "Во сколько?"),
            self_msg(3, "2025-01-01T10:01:00", "Тёмно-синего", reply_to_message_id=1),
            self_msg(4, "2025-01-01T10:01:10", "В одиннадцать", reply_to_message_id=2),
        ]
        result = build(raw, context=2)

        self.assertEqual(
            [example.completion for example in result.examples],
            ["Тёмно-синего", "В одиннадцать"],
        )
        self.assertEqual(result.stats["targets"]["merged"], 0)

    def test_gap_larger_than_limit_is_not_merged(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "первое отдельное сообщение"),
            self_msg(3, "2025-01-01T10:10:00", "второе отдельное сообщение"),
        ]
        result = build(raw, context=3, merge_gap=60)

        self.assertEqual(
            [example.completion for example in result.examples],
            ["первое отдельное сообщение", "второе отдельное сообщение"],
        )
        self.assertEqual(result.stats["targets"]["merged"], 0)

    def test_merged_chars_cap_stops_the_run(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "а" * 30),
            self_msg(3, "2025-01-01T10:01:10", "б" * 30),
        ]
        result = build(raw, context=3, max_merged_chars=40)

        self.assertEqual(len(result.examples), 2)
        self.assertEqual(result.stats["targets"]["merged"], 0)

    def test_short_fragment_merges_into_long_answer(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "не"),
            self_msg(3, "2025-01-01T10:01:20", "колян кстати в доту играл я помню"),
        ]
        result = build(raw, context=3, min_chars=8)

        self.assertEqual(len(result.examples), 1)
        self.assertEqual(result.stats["targets"]["short"], 0)

    def test_merge_gap_zero_disables_merging(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "первое сообщение тут"),
            self_msg(3, "2025-01-01T10:01:05", "второе сообщение тут"),
        ]
        result = build(raw, context=3, merge_gap=0)

        self.assertEqual(len(result.examples), 2)
        self.assertEqual(result.stats["targets"]["merged"], 0)


class ReplyTests(unittest.TestCase):
    def test_replied_message_is_placed_last_in_prompt(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "старое сообщение про принтер и бумагу"),
            msg(2, "2025-01-01T10:01:00", "другое сообщение в истории"),
            self_msg(3, "2025-01-01T10:02:00", "отвечаю на старое про бумагу", reply_to_message_id=1),
        ]
        result = build(raw, context=1)

        prompt = result.examples[0].prompt
        self.assertIn("старое сообщение про принтер и бумагу", prompt)
        self.assertNotIn("другое сообщение в истории", prompt)
        self.assertEqual(result.stats["targets"]["reply"], 1)

    def test_reply_to_own_message_is_dropped(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "begin the real context here"),
            self_msg(2, "2025-01-01T10:01:00", "первое сообщение про плату"),
            self_msg(3, "2025-01-01T10:02:00", "второе сообщение про плату", reply_to_message_id=2),
        ]
        result = build(raw, context=1, merge_gap=0)

        self.assertEqual(
            [example.completion for example in result.examples],
            ["первое сообщение про плату"],
        )
        self.assertEqual(result.stats["targets"]["self_reply"], 1)

    def test_quoted_reply_is_rendered_in_context(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "оригинал про видюху"),
            msg(2, "2025-01-01T10:01:00", "ответ на оригинал", reply_to_message_id=1),
            self_msg(3, "2025-01-01T10:02:00", "реакция на ответ про видюху"),
        ]
        result = build(raw, context=2)

        prompt = result.examples[0].prompt
        self.assertIn('(в ответ на Аня: "оригинал про видюху")', prompt)


class SplitTests(unittest.TestCase):
    def test_chronological_split_with_explicit_boundaries(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "контекст перед первым сообщением"),
            self_msg(2, "2025-01-02T10:00:00", "это сообщение попадает в train"),
            msg(3, "2025-02-01T10:00:00", "контекст перед вторым сообщением"),
            self_msg(4, "2025-02-02T10:00:00", "это сообщение попадает в val"),
            msg(5, "2025-03-01T10:00:00", "контекст перед третьим сообщением"),
            self_msg(6, "2025-03-02T10:00:00", "это сообщение попадает в test"),
        ]
        result = build(
            raw,
            context=1,
            val_from=datetime(2025, 2, 1),
            test_from=datetime(2025, 3, 1),
        )
        self.assertEqual(
            [example.split for example in result.examples], ["train", "val", "test"]
        )
        self.assertEqual(result.stats["splits"]["train"]["examples"], 1)
        self.assertEqual(result.stats["splits"]["val"]["examples"], 1)
        self.assertEqual(result.stats["splits"]["test"]["examples"], 1)

    def test_default_boundaries_split_by_time_span(self):
        raw = [
            msg(1, "2025-01-01T00:00:00", "контекст в самом начале истории"),
            self_msg(2, "2025-01-02T00:00:00", "раннее сообщение для train"),
            self_msg(3, "2025-10-10T00:00:00", "среднее сообщение для val"),
            self_msg(4, "2025-11-20T00:00:00", "позднее сообщение для test"),
        ]
        result = build(raw, context=3)
        self.assertEqual(
            [example.split for example in result.examples], ["train", "val", "test"]
        )

    def test_invalid_boundary_order_is_rejected(self):
        raw = [self_msg(1, "2025-01-01T00:00:00", "какое-то сообщение тут")]
        with self.assertRaises(ValueError):
            build(
                raw,
                val_from=datetime(2025, 3, 1),
                test_from=datetime(2025, 2, 1),
            )


class ContextTests(unittest.TestCase):
    def test_only_last_messages_and_no_target_in_prompt(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "первое сообщение в истории"),
            msg(2, "2025-01-01T10:01:00", "второе сообщение в истории"),
            msg(3, "2025-01-01T10:02:00", "третье сообщение в истории"),
            self_msg(4, "2025-01-01T10:03:00", "ответ на последние два сообщения"),
        ]
        result = build(raw, context=2)
        prompt = result.examples[0].prompt
        self.assertIn(DEFAULT_SYSTEM_PROMPT, prompt)
        self.assertIn("[Аня]: второе сообщение в истории", prompt)
        self.assertIn("[Аня]: третье сообщение в истории", prompt)
        self.assertNotIn("первое сообщение", prompt)
        self.assertNotIn("ответ на последние", prompt)
        self.assertEqual(result.examples[0].context_size, 2)
        self.assertEqual(result.stats["context"]["max"], 2)

    def test_target_without_context_is_dropped(self):
        raw = [self_msg(1, "2025-01-01T10:00:00", "самое первое сообщение")]
        result = build(raw, context=4)
        self.assertEqual(result.examples, [])
        self.assertEqual(result.stats["targets"]["no_context"], 1)

    def test_short_context_messages_are_kept(self):
        raw = [
            msg(1, "2025-01-01T10:00:00", "ок"),
            self_msg(2, "2025-01-01T10:01:00", "это достаточно длинный ответ"),
        ]
        result = build(raw, context=4, min_chars=8)
        self.assertIn("[Аня]: ок", result.examples[0].prompt)


class StatsTests(unittest.TestCase):
    def test_max_examples_caps_each_split(self):
        raw = [msg(0, "2025-01-01T09:00:00", "контекст для всех сообщений")]
        for index in range(5):
            raw.append(
                self_msg(
                    index + 1,
                    f"2025-01-01T10:0{index}:00",
                    f"уникальное сообщение номер {index}",
                )
            )
        result = build(
            raw,
            context=1,
            max_examples=2,
            val_from=datetime(2025, 6, 1),
            test_from=datetime(2025, 7, 1),
            merge_gap=0,
        )
        self.assertEqual(len(result.examples), 2)
        self.assertEqual(result.stats["splits"]["train"]["examples"], 2)
        self.assertEqual(result.stats["splits"]["train"]["available"], 5)
        self.assertEqual(result.stats["splits"]["train"]["dropped_by_max_examples"], 3)

    def test_stats_counters_are_complete(self):
        raw = [
            {"id": 1, "type": "service", "date": "2025-01-01T10:00:00"},
            msg(2, "2025-01-01T10:01:00", "нормальный контекст для ответа"),
            self_msg(3, "2025-01-01T10:02:00", "ответ на этот контекст"),
        ]
        result = build(
            raw,
            context=1,
            val_from=datetime(2025, 6, 1),
            test_from=datetime(2025, 7, 1),
        )
        stats = result.stats
        self.assertEqual(stats["messages_total"], 3)
        self.assertEqual(stats["targets"]["total"], 1)
        self.assertEqual(stats["targets"]["kept"], 1)
        self.assertEqual(stats["splits"]["train"]["examples"], 1)
        self.assertTrue(stats["dates"]["from"])
        self.assertTrue(stats["dates"]["val_from"])
        self.assertIn("pii_replacements", stats)


class MultiSourceTests(unittest.TestCase):
    def test_sources_keep_their_own_context_and_share_dedupe(self):
        source_a = [
            msg(1, "2025-01-01T10:00:00", "привет из группы"),
            self_msg(2, "2025-01-01T10:01:00", "ответ один"),
        ]
        source_b = [
            msg(1, "2025-01-02T10:00:00", "привет из лички"),
            self_msg(2, "2025-01-02T10:01:00", "ответ два"),
            self_msg(3, "2025-01-02T10:02:00", "ответ один"),
        ]
        result = build_examples_multi(
            [source_a, source_b],
            self_id=SELF_ID,
            context=1,
            val_from=datetime(2025, 1, 2),
            test_from=datetime(2025, 1, 3),
            merge_gap=0,
        )
        self.assertEqual([ex.completion for ex in result.examples], ["ответ один", "ответ два"])
        self.assertIn("привет из группы", result.examples[0].prompt)
        self.assertNotIn("привет из лички", result.examples[0].prompt)
        self.assertIn("привет из лички", result.examples[1].prompt)
        self.assertNotIn("привет из группы", result.examples[1].prompt)
        self.assertEqual(result.examples[0].split, "train")
        self.assertEqual(result.examples[1].split, "val")
        self.assertEqual(result.stats["sources"], 2)
        self.assertEqual(result.stats["targets"]["duplicate"], 1)


class CliTests(unittest.TestCase):
    def _write_export(self, root: Path) -> Path:
        raw = {
            "name": "synthetic",
            "type": "private_supergroup",
            "messages": [
                msg(1, "2025-01-01T10:00:00", "контекст перед ответом"),
                self_msg(2, "2025-01-01T10:01:00", "ответ в рамках теста"),
                msg(3, "2025-02-01T10:00:00", "ещё один контекст перед ответом"),
                self_msg(4, "2025-02-02T10:01:00", "второй ответ в рамках теста"),
                msg(5, "2025-03-01T10:00:00", "третий контекст перед ответом"),
                self_msg(6, "2025-03-02T10:01:00", "третий ответ в рамках теста"),
            ],
        }
        path = root / "export.json"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return path

    def test_cli_writes_prompt_completion_jsonl(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            export = self._write_export(root_path)
            out_dir = root_path / "out"
            code = main(
                [
                    "--input",
                    str(export),
                    "--out-dir",
                    str(out_dir),
                    "--self-id",
                    SELF_ID,
                    "--val-from",
                    "2025-02-01",
                    "--test-from",
                    "2025-03-01",
                ]
            )
            self.assertEqual(code, 0)
            for split in ("train", "val", "test"):
                rows = (out_dir / f"{split}.jsonl").read_text(encoding="utf-8")
                lines = [json.loads(line) for line in rows.splitlines()]
                self.assertEqual(len(lines), 1)
                self.assertEqual(set(lines[0]), {"prompt", "completion"})
                self.assertIn("[Аня]:", lines[0]["prompt"])
                self.assertTrue(lines[0]["completion"])
            stats = json.loads((out_dir / "stats.json").read_text(encoding="utf-8"))
            self.assertEqual(stats["targets"]["kept"], 3)
            self.assertEqual(stats["splits"]["test"]["examples"], 1)

    def test_cli_stats_only_writes_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            export = self._write_export(root_path)
            out_dir = root_path / "out"
            code = main(
                [
                    "--input",
                    str(export),
                    "--out-dir",
                    str(out_dir),
                    "--self-id",
                    SELF_ID,
                    "--stats-only",
                ]
            )
            self.assertEqual(code, 0)
            self.assertFalse(out_dir.exists())

    def test_cli_reports_missing_input(self):
        with tempfile.TemporaryDirectory() as root:
            code = main(["--input", str(Path(root) / "nope.json"), "--stats-only"])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
