import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.enums import ChatType
from aiogram.types import Chat, Message, User

from sanya.addressing import fetch_bot_user, resolve_addressing
from sanya.database import Database
from sanya.handlers.hardware import cmd_hardware
from sanya.handlers.memory import cmd_forgetme
from sanya.intent import Mode
from sanya.lore import INITIAL_CHATS_LORE, INITIAL_KENTS_PROFILES
from sanya.observations import extract_self_facts
from sanya.repository import Repository
from sanya.schema import initialize
from sanya.services.announcement_facts import Fact, collect_pinned_facts, missing_facts
from sanya.services.booru_confirmation import PREFIX, _Pending, _pending, confirm_booru
from sanya.services.chat_reply import drop_unrequested_advice
from sanya.services.render import render_messages, valid_output
from sanya.trigger_phrases import (
    matches_trigger_phrase,
    normalize_phrase,
    valid_trigger_phrase,
)
from sanya.vocabulary import bare_definition, builtin_definition
from scripts.eval.collect_failures import is_failure
from scripts.eval.report import _interval, _metrics_section, compare_markdown
from scripts.eval.stats import compare_reports
from scripts.finetune.distill_teacher import generate as distill_generate
from scripts.finetune.distill_teacher import load_prompts
from scripts.finetune.merge_lora import main as merge_main
from scripts.finetune.merge_lora import tokenizer_source


class AddressingRegressions(unittest.IsolatedAsyncioTestCase):
    def make_message(self, **extra):
        values = dict(
            text=None,
            caption=None,
            chat=SimpleNamespace(id=-100, type=ChatType.GROUP),
            reply_to_message=None,
            photo=None,
            sticker=None,
            voice=None,
            video=None,
            animation=None,
            document=None,
            audio=None,
            video_note=None,
            from_user=SimpleNamespace(id=1),
            message_id=1,
        )
        values.update(extra)
        return SimpleNamespace(**values)

    async def test_voice_and_reply_sticker_are_not_dropped_as_empty(self):
        bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(id=9)))
        message = self.make_message(voice=SimpleNamespace(file_id="v"))
        addressing = await resolve_addressing(message, bot=bot)
        self.assertIsNotNone(addressing)
        self.assertTrue(addressing.has_media)

        reply = SimpleNamespace(
            sticker=SimpleNamespace(emoji="🐳", set_name="whales"), from_user=None
        )
        message = self.make_message(reply_to_message=reply)
        addressing = await resolve_addressing(message, bot=bot)
        self.assertIsNotNone(addressing)
        self.assertTrue(addressing.has_reply_sticker)

    async def test_bot_identity_supports_me_and_survives_get_me_errors(self):
        bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=9)))
        self.assertEqual((await fetch_bot_user(bot)).id, 9)

        async def broken():
            raise RuntimeError("network")

        self.assertIsNone(
            await fetch_bot_user(SimpleNamespace(get_me=broken))
        )


class ObservationAndFactsRegressions(unittest.TestCase):
    def test_self_fact_is_updated_when_addressing_bot(self):
        self.assertEqual(
            dict(extract_self_facts("Саня, у меня RTX 4080")),
            {"hardware_gpu": "Видеокарта: RTX 4080"},
        )

    def test_hall_after_time_is_not_confused_with_hour(self):
        facts = collect_pinned_facts(
            [{"role": "user", "content": "Собираемся 18:30 зал 3, афиша «Кот»"}],
            "Напиши текст афиши",
        )
        values = {fact.kind: fact.value for fact in facts}
        self.assertEqual(values["hall"], "3")
        self.assertEqual(values["time"], "18:30")
        self.assertEqual(
            missing_facts("В 18:30, зал 3, выступает кот", [Fact("title", "Кот")]),
            [],
        )
        self.assertTrue(
            missing_facts("который час", [Fact("title", "Кот")]),
        )


class HardwareAndMemoryRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_hardware_reply_to_kent_and_self_facts_for_member(self):
        message = SimpleNamespace(
            text="/железо",
            reply=AsyncMock(),
            chat=SimpleNamespace(id=-100),
            from_user=SimpleNamespace(id=7),
            reply_to_message=SimpleNamespace(
                from_user=SimpleNamespace(id=next(iter(INITIAL_KENTS_PROFILES)))
            ),
        )
        db = SimpleNamespace(run=AsyncMock())
        await cmd_hardware(message, db)
        self.assertNotIn("Не нашёл", message.reply.await_args.args[0])

        message.reply_to_message = SimpleNamespace(from_user=SimpleNamespace(id=8))
        db.run.return_value = [
            {"fact_key": "self_report:-100:hardware_gpu", "fact_text": "RTX 3070"}
        ]
        await cmd_hardware(message, db)
        self.assertIn("RTX 3070", message.reply.await_args.args[0])
        self.assertIn("С его слов", message.reply.await_args.args[0])

    async def test_forgetme_reply_without_author_does_not_clear_caller(self):
        message = SimpleNamespace(
            text="/forgetme",
            chat=SimpleNamespace(id=-100, type=ChatType.SUPERGROUP),
            from_user=SimpleNamespace(id=7, username="admin", first_name="Admin"),
            reply_to_message=SimpleNamespace(from_user=None),
            reply=AsyncMock(),
        )
        db = SimpleNamespace(run=AsyncMock())
        with patch(
            "sanya.handlers.memory.check_is_admin", AsyncMock(return_value=True)
        ):
            await cmd_forgetme(message, db)
        self.assertIn("Не понял", message.reply.await_args.args[0])
        db.run.assert_not_awaited()


class DatabaseRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_memory_database_and_lifecycle_errors(self):
        db = Database(":memory:")
        with self.assertRaises(RuntimeError):
            await db.run(Repository.get_chat_reply_mode, 1)
        async with db:
            self.assertEqual(await db.run(Repository.get_chat_reply_mode, 1), "normal")
        with self.assertRaises(RuntimeError):
            await db.run(Repository.get_chat_reply_mode, 1)
        await db.__aexit__(None, None, None)  # double close is safe

    async def test_two_connections_share_file(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "two.db"
            async with Database(path) as first, Database(path) as second:
                await first.run(Repository.register_member_sync_chat, -100, "A")
                self.assertEqual(
                    await second.run(Repository.get_chat_reply_mode, -100), "normal"
                )
                await second.run(Repository.set_chat_reply_mode, -100, "safe")
                self.assertEqual(
                    await first.run(Repository.get_chat_reply_mode, -100), "safe"
                )


class RenderAndTextRegressions(unittest.TestCase):
    def test_html_escaping_does_not_overflow_message_budget(self):
        text = "&" * 3800
        chunks = render_messages(text, detailed=True)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-16-le")) // 2, 3800)

    def test_large_code_block_is_chunked_without_losing_code(self):
        body = "\n".join(f"line {i} {'x' * 80}" for i in range(100))
        chunks = render_messages(f"```python\n{body}\n```", detailed=True)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk.startswith("<pre>") for chunk in chunks))
        joined = "".join(chunks)
        self.assertEqual(joined.count("&lt;") , 0)
        self.assertIn("line 0", joined)
        self.assertIn("line 99", joined)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-16-le")) // 2, 3900)

    def test_valid_output_checks_json_block(self):
        self.assertFalse(valid_output('```json\n{"a": }\n```', Mode.CODE))
        self.assertTrue(valid_output('```json\n{"a": 1}\n```', Mode.CODE))

    def test_trigger_phrase_normalization_matches_vocabulary(self):
        self.assertEqual(normalize_phrase("  Ёлка  ‑  бот "), "елка - бот")
        self.assertTrue(matches_trigger_phrase("Саня-бот", "саня‑бот"))
        self.assertFalse(valid_trigger_phrase("эй\u200bбрат"))

    def test_builtin_and_bare_definition_edges(self):
        self.assertEqual(builtin_definition("что за сотика?")[0], "сотик")
        self.assertIsNone(bare_definition("как тебя"))
        self.assertEqual(bare_definition("Меня ебют")[0], "меня ебут или сосал")

    def test_unrequested_advice_keeps_first_line(self):
        text = (
            "Проверь драйвер и переустанови всё полностью, это очень длинная "
            "рекомендация которая не должна была попасть в ответ компьютеру"
        )
        self.assertEqual(drop_unrequested_advice(text), text.strip())


class RepositoryRegressions(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        initialize(self.conn)
        self.repo = Repository(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_default_pack_protected_even_with_zero_flag(self):
        self.repo.add_sticker_pack("BasePack", "Старый заголовок", is_default=False)
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO sticker_packs (pack_name, title, is_default) "
                "VALUES ('BasePack', 'Старый заголовок', 0)"
            )
        self.repo.add_sticker_pack("BasePack", "Новый заголовок")
        row = self.conn.execute(
            "SELECT title FROM sticker_packs WHERE pack_name = 'BasePack'"
        ).fetchone()
        self.assertEqual(row["title"], "Старый заголовок")

    def test_queue_status_guards_and_reenqueue_timestamp(self):
        self.repo.save_queued_request(-100, 1, "{}", 7)
        with self.conn:
            self.conn.execute(
                "UPDATE queued_requests SET created_at = datetime('now', '-30 hours')"
            )
        self.repo.finish_queued_request(-100, 1, "done")
        self.assertEqual(self.repo.begin_queued_request(-100, 1), 0)
        with self.assertRaises(ValueError):
            self.repo.set_queued_request_status(-100, 1, "typo")
        self.repo.save_queued_request(-100, 1, "{}", 7)
        row = self.repo.get_queued_request(-100, 1)
        cutoff = self.conn.execute(
            "SELECT created_at > datetime('now', '-1 hours') FROM queued_requests"
        ).fetchone()[0]
        self.assertEqual(cutoff, 1)
        self.assertEqual(row["status"], "queued")

    def test_chat_members_deduplicate_user_id(self):
        self.repo.replace_chat_members(
            -100,
            [
                (2, "Аня", "", "", False),
                (2, "Аня2", "", "", False),
                (3, "Боря", "", "", False),
            ],
        )
        roster = self.repo.get_member_roster(-100)["members"]
        self.assertEqual(len(roster), 2)
        self.assertEqual(
            next(row["first_name"] for row in roster if row["user_id"] == 2),
            "Аня2",
        )

    def test_clear_profile_removes_extra_tables(self):
        self.repo.record_auto_fact("user", 7, "self_report:-100:hardware_gpu", "RTX")
        self.repo.set_kent_blocked(-100, 7, True)
        self.repo.replace_chat_members(-100, [(7, "A", "", "", False)])
        self.repo.request_draw_access(-100, 7, "a" * 22)
        self.assertEqual(self.repo.clear_user_data(7, delete_profile=True), (0, False))
        self.assertFalse(self.repo.is_kent_blocked(-100, 7))
        self.assertEqual(self.repo.get_member_roster(-100)["members"], [])
        self.assertIsNone(self.repo.get_draw_access(-100, 7))

    def test_draw_access_lists_pending_before_allowed(self):
        self.repo.request_draw_access(-100, 2, "a" * 22)
        self.repo.decide_draw_access("a" * 22, "allow")
        self.repo.request_draw_access(-100, 3, "b" * 22)
        rows = self.repo.list_active_draw_access(0, 10)
        self.assertEqual([row["state"] for row in rows], ["pending", "allowed"])
        with self.assertRaises(ValueError):
            self.repo.decide_draw_access("b" * 22, "typo")

    def test_save_chat_answer_is_idempotent_on_replay(self):
        self.repo.save_message(-100, 1, None, 7, "user", "user", "привет")
        self.assertTrue(self.repo.save_chat_answer(-100, [10, 11], 1, 99, "ответ"))
        self.assertTrue(self.repo.save_chat_answer(-100, [10, 11], 1, 99, "ответ"))
        rows = self.conn.execute(
            "SELECT message_id FROM messages WHERE chat_id = -100 AND role = 'assistant' "
            "ORDER BY message_id"
        ).fetchall()
        self.assertEqual([row[0] for row in rows], [10, 11])

    def test_schema_migration_replaces_unknown_reply_mode(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE chat_reply_modes (chat_id INTEGER PRIMARY KEY, mode TEXT)")
        conn.execute("INSERT INTO chat_reply_modes VALUES (-100, 'weird')")
        initialize(conn)
        mode = conn.execute(
            "SELECT mode FROM chat_reply_modes WHERE chat_id = -100"
        ).fetchone()[0]
        self.assertEqual(mode, "normal")
        conn.close()

    def test_full_forget_removes_linked_bot_answers_only(self):
        self.repo.save_message(-100, 1, None, 7, "user", "user", "мой вопрос")
        self.repo.save_chat_answer(-100, [10, 11], 1, 99, "ответ с текстом")
        self.repo.save_message(-100, 2, None, 8, "other", "user", "чужой")
        self.repo.save_chat_answer(-100, [20], 2, 99, "чужой ответ")
        self.assertEqual(self.repo.clear_user_data(7, delete_profile=False), (1, False))
        rows = self.conn.execute(
            "SELECT role, content FROM messages WHERE chat_id = -100 ORDER BY id"
        ).fetchall()
        self.assertEqual(
            [(row["role"], row["content"]) for row in rows],
            [("user", "чужой"), ("assistant", "чужой ответ")],
        )

    def test_sticker_packs_are_scoped_per_chat(self):
        stickers = [
            {
                "file_id": "f1",
                "file_unique_id": "u1",
                "pack_name": "ChatPack",
                "emoji": "😁",
                "sanya_weight": 10.0,
            }
        ]
        self.repo.add_sticker_pack(
            "ChatPack", "Chat pack", added_by=1, chat_id=-100, stickers=stickers
        )
        self.assertIsNotNone(
            self.repo.get_random_sticker(emoji="😁", chat_id=-100)
        )
        self.assertIsNone(self.repo.get_random_sticker(emoji="😁", chat_id=-200))
        self.assertTrue(
            self.repo.remove_sticker_pack("ChatPack", chat_id=-200) is False
        )
        self.repo.add_sticker_pack(
            "ChatPack", "Chat pack", added_by=2, chat_id=-200, stickers=[]
        )
        self.assertTrue(self.repo.remove_sticker_pack("ChatPack", chat_id=-100))
        self.assertIsNotNone(
            self.repo.get_random_sticker(emoji="😁", chat_id=-200)
        )
        self.assertTrue(self.repo.remove_sticker_pack("ChatPack", chat_id=-200))
        self.assertEqual(self.repo.get_cached_stickers_count("ChatPack"), 0)
        self.assertIsNone(self.repo.get_random_sticker(emoji="😁", chat_id=-200))

    def test_restore_initial_chat_lore_adds_missing_without_touching_manual(self):
        chat_id = next(iter(INITIAL_CHATS_LORE))
        self.repo.add_chat_lore_entry(chat_id, "Test", "Ручной факт")
        self.assertTrue(self.repo.restore_single_chat_lore(chat_id))
        contents = [row["content"] for row in self.repo.get_chat_lore_entries(chat_id)]
        self.assertIn("Ручной факт", contents)
        self.assertGreaterEqual(len(contents), 2)
        before = list(contents)
        self.assertTrue(self.repo.restore_single_chat_lore(chat_id))
        self.assertEqual(
            [row["content"] for row in self.repo.get_chat_lore_entries(chat_id)],
            before,
        )


class ServiceRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_booru_confirmation_restores_token_if_enqueue_fails(self):
        group = Chat(id=-10, type="group")
        author = User(id=7, is_bot=False, first_name="Author")
        prompt = Message(
            message_id=8, date=datetime.now(timezone.utc), chat=group
        )
        message = SimpleNamespace(
            chat=group,
            from_user=author,
            sender_chat=None,
            reply=AsyncMock(return_value=prompt),
        )
        token = "tok-enqueue-fail"
        _pending[token] = _Pending(message, 8, "cat", float("inf"), False)
        self.addCleanup(lambda: _pending.pop(token, None))
        callback = SimpleNamespace(
            data=PREFIX + token,
            message=prompt,
            from_user=author,
            answer=AsyncMock(),
        )
        requests = SimpleNamespace(enqueue=AsyncMock(side_effect=RuntimeError("boom")))
        with self.assertRaises(RuntimeError):
            await confirm_booru(callback, requests)
        self.assertIn(token, _pending)

    async def test_safe_mode_blocks_all_generation_commands(self):
        from sanya.handlers import media

        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "safe.db") as db:
                await db.run(Repository.set_chat_reply_mode, -100, "safe")
                requests = SimpleNamespace(enqueue=AsyncMock())
                for handler, text in (
                    (media.cmd_search, "/s RTX 3070"),
                    (media.cmd_booru, "/booru mlp"),
                    (media.cmd_slop, "/slop mlp"),
                    (media.cmd_code, "/код Python"),
                    (media.cmd_prompt, "/промпт пони"),
                ):
                    message = SimpleNamespace(
                        text=text,
                        chat=SimpleNamespace(id=-100, type=ChatType.GROUP),
                        from_user=SimpleNamespace(id=7, is_bot=False),
                        reply=AsyncMock(),
                    )
                    await handler(message, requests, db)
                    requests.enqueue.assert_not_awaited()
                    self.assertIn("сейф", message.reply.await_args.args[0])

    async def test_chat_admin_cannot_mutate_global_kent_dossier(self):
        from sanya.handlers import lore_panel, memory
        from sanya.repository import Repository

        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "rights.db") as db:
                await db.run(Repository.add_kent_fact_entry, 1005211563, "Секрет")
                message = SimpleNamespace(
                    text="/setkent 1005211563 Новый факт",
                    chat=SimpleNamespace(id=-100, type=ChatType.GROUP),
                    from_user=SimpleNamespace(id=7, username="local", first_name="Admin"),
                    reply=AsyncMock(),
                    reply_to_message=None,
                )
                async def is_admin(chat, user_id):
                    return chat is not None and chat.id == -100

                with patch("sanya.handlers.memory.check_is_admin", is_admin):
                    await memory.cmd_setkent(message, db)
                self.assertIn("владелец", message.reply.await_args.args[0])
                rows = await db.run(Repository.get_kent_fact_entries, 1005211563)
                contents = [row["content"] for row in rows]
                self.assertIn("Секрет", contents)
                self.assertNotIn("Новый факт", contents)

                with patch("sanya.handlers.lore_panel.check_is_admin", is_admin):
                    self.assertFalse(
                        await lore_panel._can_manage(
                            message.chat, 7, 1005211563
                        )
                    )
                    self.assertTrue(await lore_panel._can_manage(message.chat, 7, 0))

                from sanya.services import image_generation

                provider = SimpleNamespace(
                    generate=AsyncMock(
                        side_effect=image_generation.ImageProviderError(500)
                    )
                )
                llm = SimpleNamespace(
                    rewrite_image_prompt=AsyncMock(return_value="prompt")
                )
                draw_message = SimpleNamespace(
                    chat=SimpleNamespace(id=42, type=ChatType.PRIVATE),
                    from_user=SimpleNamespace(id=42),
                    reply=AsyncMock(),
                    reply_photo=AsyncMock(),
                )
                service = image_generation.ImageGeneration(provider, db, llm)
                self.assertTrue(service.start(draw_message, "трамвай"))
                await service._task
                day = datetime.now(timezone.utc).date().isoformat()
                quota = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT COUNT(*) FROM image_generation_quota WHERE day_utc = ?",
                        (day,),
                    ).fetchone()[0]
                )
                user_quota = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT COUNT(*) FROM image_generation_user_quota WHERE day_utc = ? AND user_id = 42",
                        (day,),
                    ).fetchone()[0]
                )
                self.assertEqual((quota, user_quota), (0, 0))

    async def test_dialogue_notes_clamps_lore_level(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "notes.db") as db:
                await db.run(
                    Repository.add_chat_lore_entry,
                    -100,
                    "Чат",
                    "Тема турнира по шахматам.",
                    1,
                )
                from sanya.services.dialogue_notes import _collect

                notes, _ = await db.run(
                    _collect, 7, -100, "расскажи про шахматы", False, lore_level=99
                )
                self.assertIsInstance(notes, list)
                notes, _ = await db.run(
                    _collect, 7, -100, "расскажи про шахматы", False, lore_level=-5
                )
                self.assertIsInstance(notes, list)


class EvalScriptRegressions(unittest.TestCase):
    def test_cli_errors_are_controlled_and_think_policy_wins(self):
        from scripts.eval import cli

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            self.assertEqual(
                cli.main(["validate", "--cases", str(root_path / "missing.jsonl")]),
                1,
            )
            bad = root_path / "bad.json"
            bad.write_text("{oops", encoding="utf-8")
            self.assertEqual(
                cli.main(
                    [
                        "compare",
                        "--baseline",
                        str(bad),
                        "--candidate",
                        str(bad),
                    ]
                ),
                1,
            )
            cases = root_path / "cases.jsonl"
            cases.write_text(
                json.dumps(
                    {
                        "id": "a",
                        "mode": "chat",
                        "chat_type": "private",
                        "messages": ["привет"],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            seen = {}

            async def fake_run(case_list, config, **kwargs):
                seen["config"] = config
                return {
                    "manifest": {"model": config.model},
                    "cases": [],
                    "summary": {
                        "total": 1,
                        "evaluated": 1,
                        "coverage": 1.0,
                        "passed": 1,
                        "quality": 1.0,
                        "statuses": {"ok": 1},
                        "metrics": {},
                    },
                }

            with patch("scripts.eval.cli.run_cases", side_effect=fake_run):
                code = cli.main(
                    [
                        "run",
                        "--cases",
                        str(cases),
                        "--think",
                        "--thinking-policy",
                        "never",
                        "--out",
                        str(root_path / "out.json"),
                    ]
                )
            self.assertEqual(code, 0)
            self.assertFalse(seen["config"].think)
            self.assertEqual(seen["config"].thinking_policy, "never")
            with self.assertRaises(SystemExit):
                cli.main(
                    [
                        "run",
                        "--cases",
                        str(cases),
                        "--limit",
                        "0",
                        "--out",
                        str(root_path / "out.json"),
                    ]
                )

    def test_dataset_strict_types_and_coverage_unknown_taxonomy(self):
        from scripts.eval.coverage import coverage_gaps
        from scripts.eval.dataset import Case, load_cases

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cases.jsonl"
            base = {
                "id": "a",
                "mode": "chat",
                "chat_type": "private",
                "messages": ["привет"],
            }
            for patch in (
                {"setup": []},
                {"expect": 0},
                {"flaky": "yes"},
                {"source": 0},
            ):
                path.write_text(
                    json.dumps({**base, **patch}) + "\n", encoding="utf-8"
                )
                with self.subTest(patch=patch), self.assertRaises(ValueError):
                    load_cases(path)
        case = Case(
            id="weird",
            mode="voice",
            chat_type="private",
            messages=("привет",),
        )
        self.assertIn("- неизвестный mode: voice", coverage_gaps([case]))

    def test_runner_command_e2e_surfaces_worker_exception(self):
        import asyncio
        from types import SimpleNamespace

        from scripts.eval import runner

        case = SimpleNamespace(
            id="e2e",
            mode="chat",
            chat_type="private",
            messages=("/s RTX 3070",),
            command="search",
            command_e2e=True,
            setup={},
            expect=(),
            forbid=(),
            min_chars=None,
            max_chars=None,
            allow_empty=False,
            flaky=False,
        )
        llm = SimpleNamespace(
            model="m",
            calls=[],
            generate=AsyncMock(),
        )
        with patch(
            "scripts.eval.runner.process_chat_message",
            AsyncMock(side_effect=RuntimeError("pipeline boom")),
        ):
            result = asyncio.run(
                runner.run_case(case, runner.RunConfig(timeout=1.0), 42, llm=llm)
            )
        self.assertEqual(result["status"], "error")
        self.assertIn("pipeline boom", result["error"])

    def test_train_dpo_skips_identical_chosen_and_rejected(self):
        from scripts.finetune.train_dpo import load_pairs

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "pairs.jsonl"
            path.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {"prompt": "p", "chosen": "same", "rejected": "same"}
                        ),
                        json.dumps(
                            {"prompt": "p", "chosen": "good", "rejected": "bad"}
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            pairs = load_pairs(path)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["chosen"], "good")


class EvalAsyncRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_eval_llm_summarize_dialogue_contract(self):
        import httpx

        from scripts.eval.runner import EvalLLM

        seen = []

        def respond(request):
            payload = json.loads(request.content)
            seen.append(payload)
            return httpx.Response(
                200,
                json={
                    "message": {"content": '{"summary":"Кратко о главном"}'},
                    "done_reason": "stop",
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        ) as client:
            llm = EvalLLM(
                model="m",
                base_url="http://x",
                seed=42,
                client=client,
            )
            result = await llm.summarize_dialogue(
                [{"role": "user", "content": "факт"}]
            )
        self.assertEqual(result, "Кратко о главном")
        self.assertFalse(seen[0]["think"])
        self.assertEqual(seen[0]["format"], "json")


class ScriptRegressions(unittest.TestCase):
    def test_eval_stats_rejects_duplicate_pairs_and_manifest_drift(self):
        case = {"id": "a", "seed": 42, "status": "ok", "quality": {"passed": True}}
        duplicate = {"cases": [case, case]}
        with self.assertRaises(ValueError):
            compare_reports(duplicate, duplicate)
        baseline = {
            "manifest": {"dataset_sha256": "x", "prompts_sha256": "p1"},
            "cases": [case, {**case, "seed": 43}],
        }
        candidate = {
            "manifest": {"dataset_sha256": "x", "prompts_sha256": "p2"},
            "cases": [case, {**case, "seed": 43}],
        }
        result = compare_reports(baseline, candidate)
        self.assertFalse(result["comparable"])
        self.assertIn("prompts_sha256", result["reason"])

    def test_report_interval_rejects_bool_and_falls_back_metrics(self):
        self.assertEqual(_interval(True, 0.5), "—")
        section = "\n".join(
            _metrics_section(
                {},
                {"metrics": {"no_retry_rate": None, "first_pass_success": 0.5}},
            )
        )
        self.assertIn("50.0%", section)
        markdown = compare_markdown(
            {
                "comparable": True,
                "pairs": "2",
                "wins": "1",
                "losses": "1",
                "ties": "0",
                "mcnemar_p": 1.0,
                "mean_delta": 0.0,
                "ci_low": -0.5,
                "ci_high": 0.5,
            }
        )
        self.assertIn("| pairs | 0 |", markdown)

    def test_collect_failures_passed_is_authoritative(self):
        self.assertFalse(
            is_failure({"status": "error", "quality": {"passed": True}})
        )
        self.assertFalse(is_failure({"status": "skipped"}))
        self.assertTrue(is_failure({"status": "error", "quality": {"passed": False}}))

    def test_distill_teacher_rejects_non_object_and_short_post_truncation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "in.jsonl"
            path.write_text('["not", "object"]\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_prompts(path)
        rows = distill_generate(
            ["p"],
            system_prompt="sys",
            model="m",
            base_url="http://x",
            timeout=1,
            min_chars=11,
            max_chars=10,
            seed=1,
            options={},
            chat_fn=lambda request: "abcdefghij klmnop",
        )
        self.assertEqual(rows, [])

    def test_merge_lora_preflight_and_tokenizer_source(self):
        self.assertEqual(
            merge_main(["--adapter", "missing-adapter-dir", "--output", "merged"]),
            1,
        )
        with tempfile.TemporaryDirectory() as root:
            adapter = Path(root) / "adapter"
            adapter.mkdir()
            (adapter / "tokenizer_config.json").write_text("{}", encoding="utf-8")
            self.assertEqual(tokenizer_source("base/model", str(adapter)), str(adapter))
            empty = Path(root) / "empty"
            empty.mkdir()
            self.assertEqual(tokenizer_source("base/model", str(empty)), "base/model")

if __name__ == "__main__":
    unittest.main()
