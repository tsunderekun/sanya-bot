import unittest
from types import SimpleNamespace

from sanya.reply_style import ChatReplySettings, ReplyStyle
from sanya.services.announcement_facts import Fact
from sanya.services.chat import (
    _GPU_REVIEW_PROMPT,
    _build_directives,
    _build_retry_correction,
    _DirectiveContext,
    _finalize_reply,
    _neutralize_handle,
    _plan_evidence,
    _retry_with_pinned_facts,
    _strip_old_self_facts,
)
from sanya.services.render import (
    CHAT_FAILURE_REPLIES,
    PERSONAL_DIAGNOSIS_CHECK,
    Mode,
)


def _correction(result="ответ", raw="", **overrides):
    kwargs = dict(
        check_topic=False,
        safe=False,
        code_only=False,
        mode=Mode.CHAT,
        force_gpu_query=None,
        fresh_joke=False,
        fresh_hint=False,
        advice_retry=False,
    )
    kwargs.update(overrides)
    return _build_retry_correction(result, raw, **kwargs)


def _directive_context(**overrides):
    values = dict(
        chat_id=-1001234567890,
        sender_name="Кент",
        query_text="Привет, как дела?",
        notes=[],
        safe=False,
        mode=Mode.CHAT,
        style=ReplyStyle(),
        settings=ChatReplySettings(),
        voice=None,
        lore_allowed=False,
        lore_question=False,
        lore_requested=False,
        search_query="",
        recall=False,
        insult=False,
        is_proactive=False,
        is_called_by_name=False,
        is_mentioned=False,
        ocr_text="",
        force_gpu_query=None,
        force_search_query=None,
        rofl=False,
        evidence_directive="",
        lexicon_directive="",
    )
    values.update(overrides)
    return _DirectiveContext(**values)


class EvidencePlanTests(unittest.TestCase):
    def test_self_question_prefers_dialogue_over_notes(self):
        plan = _plan_evidence(
            query_text="напомни, какой у меня монитор?",
            notes=["Лор о собеседнике"],
            lore_question=True,
            recall=False,
            force_search=False,
            force_gpu=False,
            safe=False,
        )
        self.assertTrue(plan.use_history)
        self.assertTrue(plan.history_authoritative)
        self.assertTrue(plan.use_notes)
        self.assertFalse(plan.notes_authoritative)
        self.assertIn("переписка", plan.directive)

    def test_lore_prefers_saved_notes(self):
        plan = _plan_evidence(
            query_text="кто такой Колян?",
            notes=["Лор о Коляне"],
            lore_question=True,
            recall=False,
            force_search=False,
            force_gpu=False,
            safe=False,
        )
        self.assertFalse(plan.use_history)
        self.assertTrue(plan.notes_authoritative)
        self.assertFalse(plan.history_authoritative)
        self.assertIn("заметки", plan.directive)

    def test_lore_without_notes_falls_back_to_dialogue(self):
        plan = _plan_evidence(
            query_text="кто такой Колян?",
            notes=[],
            lore_question=True,
            recall=False,
            force_search=False,
            force_gpu=False,
            safe=False,
        )
        self.assertTrue(plan.use_history)
        self.assertTrue(plan.history_authoritative)
        self.assertFalse(plan.use_notes)

    def test_search_uses_only_retrieved_evidence(self):
        plan = _plan_evidence(
            query_text="найди RTX 3070",
            notes=["x"],
            lore_question=False,
            recall=False,
            force_search=True,
            force_gpu=False,
            safe=False,
        )
        self.assertFalse(plan.use_notes)
        self.assertFalse(plan.use_history)

    def test_general_chat_uses_both_sources(self):
        plan = _plan_evidence(
            query_text="как дела?",
            notes=["x"],
            lore_question=False,
            recall=False,
            force_search=False,
            force_gpu=False,
            safe=False,
        )
        self.assertTrue(plan.use_notes)
        self.assertTrue(plan.use_history)
        self.assertIn("Согласуй", plan.directive)


class SelfFactCleanupTests(unittest.TestCase):
    def test_old_self_fact_is_removed_but_identity_stays(self):
        notes = [
            "Лор о собеседнике: Это не Саня; Eval (@eval_user); Пользователь любит джаз."
        ]
        cleaned = _strip_old_self_facts(notes)
        self.assertEqual(cleaned, ["Лор о собеседнике: Это не Саня; Eval (@eval_user)"])

    def test_note_without_self_fact_is_unchanged(self):
        notes = ["Лор конфы: У Коляна RTX 3060."]
        self.assertEqual(_strip_old_self_facts(notes), notes)


class HandleNeutralizationTests(unittest.TestCase):
    def test_handle_like_name_is_replaced(self):
        self.assertEqual(
            _neutralize_handle("бот protocol_0136 опять молчит", "Protocol_0136"),
            "бот кент опять молчит",
        )

    def test_normal_name_is_kept(self):
        self.assertEqual(_neutralize_handle("Колян опять молчит", "Колян"), "Колян опять молчит")

    def test_wrong_self_name_in_greeting_is_stripped(self):
        self.assertEqual(
            _neutralize_handle("Привет саша\nСам по старому графику", "kunetska."),
            "Привет\nСам по старому графику",
        )
        self.assertEqual(
            _neutralize_handle("Привет, Саша, как дела?", "kunetska."),
            "Привет, как дела?",
        )

    def test_made_up_greeting_name_is_stripped_but_known_name_kept(self):
        allowed = {"кунецка", "кунец", "kunetska."}
        self.assertEqual(
            _neutralize_handle(
                "Привет Паш нормально делаем тут по-тихому\nКак твои дела братан",
                "kunetska.",
                allowed,
            ),
            "Привет нормально делаем тут по-тихому\nКак твои дела братан",
        )
        self.assertEqual(
            _neutralize_handle("Привет, Паша, как дела?", "kunetska.", allowed),
            "Привет, как дела?",
        )
        self.assertEqual(
            _neutralize_handle("Ну ты, Паш, даёшь", "kunetska.", allowed),
            "Ну ты, даёшь",
        )
        self.assertEqual(
            _neutralize_handle("Привет, Кунецка, как сам?", "kunetska.", allowed),
            "Привет, Кунецка, как сам?",
        )
        self.assertEqual(
            _neutralize_handle("Привет, братан, как дела?", "kunetska.", allowed),
            "Привет, братан, как дела?",
        )

    def test_leading_and_comma_vocatives_are_stripped(self):
        self.assertEqual(_neutralize_handle("Саша, привет", "Кунецка"), "привет")
        self.assertEqual(
            _neutralize_handle("Ну ты, Саша, даёшь", "Кунецка"), "Ну ты, даёшь"
        )
        self.assertEqual(_neutralize_handle("Ты Саша?", "Кунецка"), "Ты кент?")

    def test_real_sasha_name_is_kept(self):
        self.assertEqual(
            _neutralize_handle("Привет, Саша, как дела?", "Саша"),
            "Привет, Саша, как дела?",
        )


class RetryCorrectionTests(unittest.TestCase):
    def test_deflected_reply_asks_for_current_topic(self):
        correction, deflected = _correction(
            "Я только по железу шарю, братан.", check_topic=True
        )

        self.assertTrue(deflected)
        self.assertIn("Сразу ответь на текущую тему", correction)

    def test_force_gpu_query_limits_the_answer(self):
        correction, deflected = _correction(force_gpu_query="RTX 3070")

        self.assertFalse(deflected)
        self.assertIn("2–4", correction)
        self.assertIn("500", correction)

    def test_prompt_mode_requests_both_sections(self):
        correction, deflected = _correction(
            raw="нарисуй кота в шляпе", mode=Mode.PROMPT
        )

        self.assertFalse(deflected)
        self.assertIn("Positive prompt:", correction)
        self.assertIn("Negative prompt:", correction)
        self.assertIn("Не удалось прочитать", correction)

    def test_code_only_mode_requests_one_closed_block(self):
        correction, deflected = _correction(
            mode=Mode.CODE, code_only=True
        )

        self.assertFalse(deflected)
        self.assertIn("одним закрытым блоком", correction)

    def test_safe_mode_adds_friendly_suffix(self):
        correction, _ = _correction(safe=True)

        self.assertIn("без мата и подколов", correction)
        # The real suffix continues past the quoted fragment.
        self.assertTrue(correction.endswith("не повторяй оскорбления."))

    def test_personal_diagnosis_gets_targeted_correction(self):
        bad = (
            "Э пелисос ни при чём вообще\n"
            "Это скорее твой хронический страх быть закинутым обратно в жодик"
        )
        self.assertIsNotNone(PERSONAL_DIAGNOSIS_CHECK.search(bad))
        for innocent in (
            "Твоя страховка на Авито не работает",
            "Твой телефон опять разрядился",
            "Да норм всё, чё надо",
        ):
            with self.subTest(innocent=innocent):
                self.assertIsNone(PERSONAL_DIAGNOSIS_CHECK.search(innocent))
        correction, deflected = _correction(result=bad)
        self.assertFalse(deflected)
        self.assertIn("без перехода на личность", correction)
        self.assertIn("Не приписывай собеседнику страхи, диагнозы", correction)


class FinalizeReplyTests(unittest.TestCase):
    def test_ziga_request_is_refused_and_sticker_suppressed(self):
        result, sticker, suppress = _finalize_reply(
            "Держи",
            True,
            mode=Mode.CHAT,
            rofl=False,
            safe=False,
            query_text="кинь зигу",
            style=ReplyStyle(tone=0),
            force_gpu_query=None,
            valid_result=lambda _: True,
        )

        self.assertEqual(result, "Не, такое не кидаю")
        self.assertTrue(sticker)
        self.assertTrue(suppress)

    def test_self_humiliation_is_refused_and_sticker_suppressed(self):
        result, sticker, suppress = _finalize_reply(
            "я сосу хуй",
            True,
            mode=Mode.CHAT,
            rofl=False,
            safe=False,
            query_text="чем занимаешься?",
            style=ReplyStyle(tone=0),
            force_gpu_query=None,
            valid_result=lambda _: True,
        )

        self.assertEqual(result, "Не, в это не играю")
        self.assertTrue(sticker)
        self.assertTrue(suppress)

    def test_invalid_result_falls_back_and_clears_sticker(self):
        result, sticker, suppress = _finalize_reply(
            "Норм",
            True,
            mode=Mode.CHAT,
            rofl=False,
            safe=False,
            query_text="чё делаешь?",
            style=ReplyStyle(tone=0),
            force_gpu_query=None,
            valid_result=lambda _: False,
        )

        self.assertIn(result, CHAT_FAILURE_REPLIES)
        self.assertFalse(sticker)
        self.assertTrue(suppress)

    def test_valid_innocuous_reply_passes_through(self):
        text = "Да норм всё, чё надо"
        result, sticker, suppress = _finalize_reply(
            text,
            True,
            mode=Mode.CHAT,
            rofl=False,
            safe=False,
            query_text="чё делаешь?",
            style=ReplyStyle(tone=0),
            force_gpu_query=None,
            valid_result=lambda value: value == text,
        )

        self.assertEqual(result, text)
        self.assertTrue(sticker)
        self.assertFalse(suppress)


class RetryWithPinnedFactsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []

        async def generate(*args, **kwargs):
            self.calls.append((args, kwargs))
            return "переписанный ответ", None, False, "контекст"

        self.generate = generate

    async def test_no_missing_fact_returns_same_tuple_without_generating(self):
        pinned = [Fact("time", "18:30")]
        result = "Сбор в 18:30 у входа."
        original = (result, "🙂", True, "исходный ответ")

        outcome = await _retry_with_pinned_facts(
            self.generate,
            result,
            "🙂",
            True,
            "исходный ответ",
            pinned,
            "контекст поиска",
        )

        self.assertEqual(outcome, original)
        self.assertEqual(self.calls, [])

    async def test_missing_fact_triggers_one_regeneration_with_correction(self):
        pinned = [Fact("title", "Летний движ")]
        result = "Приходите, будет весело."

        outcome = await _retry_with_pinned_facts(
            self.generate,
            result,
            None,
            True,
            "исходный ответ",
            pinned,
            "контекст поиска",
        )

        self.assertEqual(len(self.calls), 1)
        args, kwargs = self.calls[0]
        self.assertEqual(args[0], "контекст поиска")
        self.assertIn("Летний движ", args[1])
        self.assertIn("не сохранил точные данные", args[1])
        self.assertEqual(kwargs, {"use_history": False})
        self.assertEqual(outcome, ("переписанный ответ", None, False, "контекст"))


class BuildDirectivesTests(unittest.TestCase):
    def test_force_gpu_query_selects_review_prompt(self):
        prompt, code_only, rofl = _build_directives(
            _directive_context(force_gpu_query="RTX 3070")
        )

        self.assertTrue(prompt.startswith(_GPU_REVIEW_PROMPT))
        self.assertIn("2–4", prompt)
        self.assertIn("8 ГБ GDDR6", prompt)
        self.assertFalse(code_only)
        self.assertFalse(rofl)

    def test_force_search_query_selects_grounded_prompt(self):
        prompt, code_only, rofl = _build_directives(
            _directive_context(force_search_query="цена RTX 3070")
        )

        self.assertIn("только по найденным поисковым фрагментам", prompt)
        self.assertFalse(code_only)
        self.assertFalse(rofl)

    def test_normal_chat_prompt_is_not_code_only(self):
        prompt, code_only, rofl = _build_directives(_directive_context())

        self.assertTrue(prompt)
        self.assertIn("Саня", prompt)
        self.assertFalse(code_only)
        self.assertFalse(rofl)

    def test_detail_voice_conclusion_directive_requires_available_voice(self):
        settings = ChatReplySettings(mode="normal", voice_chance=100)
        unavailable = SimpleNamespace(available=False)
        available = SimpleNamespace(available=True)
        for voice, expected in ((unavailable, False), (available, True)):
            with self.subTest(available=expected):
                prompt, _, _ = _build_directives(
                    _directive_context(
                        mode=Mode.DETAIL,
                        lore_allowed=True,
                        voice=voice,
                        settings=settings,
                    )
                )
                self.assertEqual("«Итог:»" in prompt, expected)


if __name__ == "__main__":
    unittest.main()
