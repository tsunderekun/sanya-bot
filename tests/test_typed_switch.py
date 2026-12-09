import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sanya import config
from sanya.database import Database
from sanya.handlers.reply_style import settings_view


class TypedSwitchTests(unittest.TestCase):
    def test_file_override_and_default(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "typed_output"
            with patch.object(config, "TYPED_OUTPUT_PATH", path), patch.object(
                config, "TYPED_OUTPUT", False
            ):
                self.assertFalse(config.typed_output_enabled())

                self.assertTrue(config.set_typed_output(True))
                self.assertTrue(config.typed_output_enabled())

                self.assertTrue(config.set_typed_output(False))
                self.assertFalse(config.typed_output_enabled())

                path.unlink()
                self.assertFalse(config.typed_output_enabled())


class TypedSettingsViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_sees_typed_row(self):
        owner = next(iter(config.MODEL_SWITCH_ALLOWED_IDS))
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "settings.db") as db:
                _, keyboard = await settings_view(db, owner, "all")
        callbacks = {
            control.callback_data
            for row in keyboard.inline_keyboard
            for control in row
        }
        self.assertIn("settings:view:typed", callbacks)

    async def test_non_owner_does_not_see_typed_row(self):
        owner = next(iter(config.MODEL_SWITCH_ALLOWED_IDS))
        other = owner + 1
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "settings.db") as db:
                _, keyboard = await settings_view(db, other, "all")
        callbacks = {
            control.callback_data
            for row in keyboard.inline_keyboard
            for control in row
        }
        self.assertNotIn("settings:view:typed", callbacks)


if __name__ == "__main__":
    unittest.main()
