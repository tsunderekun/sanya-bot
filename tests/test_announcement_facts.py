import unittest

from sanya.services.announcement_facts import (
    Fact,
    collect_pinned_facts,
    missing_facts,
    pinned_directive,
)


def facts_by_kind(facts):
    return {fact.kind: fact.value for fact in facts}


class CollectPinnedFactsTests(unittest.TestCase):
    def test_collects_time_hall_and_title_from_recent_user_turns(self):
        history = [
            {"role": "assistant", "content": "Ставлю зал 9, время 09:00, «Старое»."},
            {"role": "user", "content": "Собираемся 18:30, зал 3."},
            {"role": "assistant", "content": "Понял."},
            {"role": "user", "content": "Название афиши — «Синий трактор»."},
        ]

        facts = collect_pinned_facts(history, "Напиши объявление")

        self.assertEqual(
            facts_by_kind(facts),
            {"time": "18:30", "hall": "3", "title": "Синий трактор"},
        )

    def test_ignores_assistant_messages(self):
        history = [
            {"role": "assistant", "content": "Время 18:30, зал 3, «Синий трактор»."},
        ]

        self.assertEqual(collect_pinned_facts(history, "Напиши объявление"), [])

    def test_ignores_non_authoring_requests(self):
        history = [{"role": "user", "content": "18:30, зал 3, «Синий трактор»"}]

        for current in (
            "Что там по времени?",
            "Спасибо, всё понял",
            "Напиши мне",
        ):
            with self.subTest(current=current):
                self.assertEqual(collect_pinned_facts(history, current), [])

    def test_accepts_message_tuples(self):
        history = [("user", "Встреча 19:15, зал номер 2")]

        facts = collect_pinned_facts(history, "Составь текст приглашения")

        self.assertEqual(
            facts_by_kind(facts), {"time": "19:15", "hall": "2"}
        )

    def test_several_different_times_are_not_pinned(self):
        history = [
            {"role": "user", "content": "Можно в 18:30, а можно в 19:00."},
        ]

        facts = collect_pinned_facts(history, "Напиши объявление")

        self.assertNotIn("time", facts_by_kind(facts))

    def test_repeated_same_time_is_pinned(self):
        history = [
            {"role": "user", "content": "Начало в 18:30."},
            {"role": "user", "content": "Точно в 18:30."},
        ]

        facts = collect_pinned_facts(history, "Напиши объявление")

        self.assertEqual(facts_by_kind(facts)["time"], "18:30")

    def test_hall_spelling_variants(self):
        variants = {
            "зал 3": "3",
            "зал №3": "3",
            "зал номер 3": "3",
            "3-й зал": "3",
            "третий зал": "3",
            "в третьем зале": "3",
            "зал номер три": "3",
        }

        for text, expected in variants.items():
            with self.subTest(text=text):
                history = [{"role": "user", "content": text}]
                facts = collect_pinned_facts(history, "Сделай афишу")
                self.assertEqual(facts_by_kind(facts)["hall"], expected)

    def test_title_only_from_context_and_quotes(self):
        without_context = [
            {"role": "user", "content": "Это «Синий трактор», просто цитата."}
        ]
        self.assertNotIn(
            "title",
            facts_by_kind(collect_pinned_facts(without_context, "Напиши текст")),
        )

        without_quotes = [
            {"role": "user", "content": "Название: Синий трактор"}
        ]
        self.assertNotIn(
            "title",
            facts_by_kind(collect_pinned_facts(without_quotes, "Напиши текст")),
        )

    def test_different_titles_are_not_pinned(self):
        history = [
            {"role": "user", "content": "Заголовок: «Синий трактор»"},
            {"role": "user", "content": "Заголовок: «Красный трактор»"},
        ]

        facts = collect_pinned_facts(history, "Напиши текст")

        self.assertNotIn("title", facts_by_kind(facts))

    def test_title_is_shortened_and_flat(self):
        history = [
            {
                "role": "user",
                "content": "Заголовок: «Синий\nтрактор " + "очень " * 20 + "»",
            }
        ]

        facts = collect_pinned_facts(history, "Напиши текст")
        title = facts_by_kind(facts)["title"]

        self.assertNotIn("\n", title)
        self.assertLessEqual(len(title), 80)


class PinnedDirectiveTests(unittest.TestCase):
    def test_directive_contains_exact_values_and_digit_time(self):
        directive = pinned_directive(
            [
                Fact("time", "18:30"),
                Fact("hall", "3"),
                Fact("title", "Синий трактор"),
            ]
        )

        self.assertIn("18:30", directive)
        self.assertIn("зал: 3", directive)
        self.assertIn("«Синий трактор»", directive)
        self.assertIn("время цифрами", directive)
        self.assertNotIn("?", directive)

    def test_empty_facts_have_no_directive(self):
        self.assertEqual(pinned_directive([]), "")


class MissingFactsTests(unittest.TestCase):
    def setUp(self):
        self.facts = [
            Fact("time", "18:30"),
            Fact("hall", "3"),
            Fact("title", "Синий трактор"),
        ]

    def test_normal_answer_has_no_missing_facts(self):
        answer = "Собираемся в 18:30, зал 3. Афиша — «Синий трактор»."

        self.assertEqual(missing_facts(answer, self.facts), [])

    def test_missing_time_and_title_are_reported(self):
        answer = "Собираемся вечером в третьем зале."

        missing = missing_facts(answer, self.facts)

        self.assertTrue(any("18:30" in item for item in missing))
        self.assertTrue(any("название" in item for item in missing))
        self.assertFalse(any("зал:" in item for item in missing))

    def test_hall_can_be_written_as_words(self):
        answer = "Ждём вас в третьем зале, в 18:30, «Синий трактор»."

        self.assertEqual(missing_facts(answer, self.facts), [])

    def test_title_inflections_are_accepted(self):
        answer = "В 18:30, зал 3, выступает Синего трактора."

        self.assertEqual(missing_facts(answer, [Fact("title", "Синий трактор")]), [])

    def test_time_is_not_matched_loosely(self):
        answer = "Собираемся в 18:00, зал 3, «Синий трактор»."

        self.assertIn("время: 18:30", missing_facts(answer, self.facts))


if __name__ == "__main__":
    unittest.main()
