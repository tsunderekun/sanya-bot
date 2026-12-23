import unittest

from sanya.services.safe_mode import hostile_address, safe_reply


class SafeModeGuardTests(unittest.TestCase):
    def test_safe_reply_rejects_common_insult_forms(self):
        for text in (
            "Ты долбоёб",
            "Ну ты долбоеб",
            "Ты придурок",
            "Какой же ты тупица",
            "Ты гандон",
            "Ты пидор",
        ):
            with self.subTest(text=text):
                self.assertFalse(safe_reply(text))

    def test_safe_reply_allows_inoffensive_word(self):
        self.assertTrue(safe_reply("У него лохматый кот и длинный хвост"))
        self.assertFalse(hostile_address("ты лохматый"))
        self.assertTrue(hostile_address("ты лох"))


if __name__ == "__main__":
    unittest.main()
