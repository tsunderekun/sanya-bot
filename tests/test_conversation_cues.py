import unittest

from sanya.conversation_cues import (
    fresh_topic_reply_is_on_topic,
    punchline_targeted_at_person,
)


class ConversationCueTests(unittest.TestCase):
    def test_neutral_reply_to_a_joke_is_accepted(self):
        text = "Вот это шутка с подъёмом"
        self.assertFalse(punchline_targeted_at_person(text))
        self.assertTrue(fresh_topic_reply_is_on_topic(text, is_hint=False))

    def test_generic_or_insulting_reply_is_rejected(self):
        for text in (
            "вот как",
            "ага",
            "понятно",
            "ну и прикол ты выдал",
            "это была тупая шутка",
            "ты зануда",
        ):
            with self.subTest(text=text):
                self.assertFalse(fresh_topic_reply_is_on_topic(text, is_hint=False))

    def test_hint_only_blocks_insults(self):
        self.assertTrue(
            fresh_topic_reply_is_on_topic("тут дело в другом", is_hint=True)
        )
        self.assertFalse(
            fresh_topic_reply_is_on_topic("это была тупая шутка", is_hint=True)
        )

    def test_meta_commentary_replies_are_rejected(self):
        for text in (
            'А ему ответить: "Ну ты даешь"?',
            'А ему что ответить: "Да ладно мне норм"?',
            'А ему отвечают: "Да я уже задрал"',
            "А сам-то с какой скоростью едешь, братан?",
            'Ну ты даешь, прям сам себя "удовинился" в этой игре слов',
        ):
            with self.subTest(text=text):
                self.assertFalse(fresh_topic_reply_is_on_topic(text, is_hint=False))

    def test_meta_commentary_rejected_even_for_hints(self):
        self.assertFalse(
            fresh_topic_reply_is_on_topic(
                'А ему что ответить: "Да ладно мне норм"?', is_hint=True
            )
        )
        self.assertFalse(
            fresh_topic_reply_is_on_topic(
                "А сам-то с какой скоростью едешь, братан?", is_hint=True
            )
        )

    def test_person_deflection_is_punchline(self):
        self.assertTrue(
            punchline_targeted_at_person("А сам-то с какой скоростью едешь, братан?")
        )
        self.assertFalse(
            punchline_targeted_at_person(
                "Подожди, а ты сам-то куда подниматься хочешь из этой беседы?"
            )
        )

    def test_possessive_joke_mention_and_mid_sentence_meta_are_accepted(self):
        for text in (
            "Твоя шутка про лифт зашла, давай ещё",
            "Короче мне норм зашло, а в целом история длинная и смешная",
            "В целом каламбур неплохой получился, но я бы поспорил",
        ):
            with self.subTest(text=text):
                self.assertFalse(punchline_targeted_at_person(text))
                self.assertTrue(fresh_topic_reply_is_on_topic(text, is_hint=False))
        self.assertTrue(
            punchline_targeted_at_person("Твоя шутка — говно, переделывай")
        )

    def test_concrete_joke_replies_are_accepted(self):
        for text in (
            "А ты сам-то что, от дождя прячешься сегодня?",
            "Да ты что, сам по себе кусок ткани с ручкой?",
            "Подожди, а ты сам-то куда подниматься хочешь из этой беседы?",
            "Да ты о себе возомнил-то с этим подъемом",
            "Вот это шутка с подъёмом",
        ):
            with self.subTest(text=text):
                self.assertFalse(punchline_targeted_at_person(text))
                self.assertTrue(fresh_topic_reply_is_on_topic(text, is_hint=False))
