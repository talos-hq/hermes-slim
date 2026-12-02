"""Unit tests for slim/setup.py input validation. Stdlib unittest; no Hermes import needed.

    python -m unittest discover -s slim/tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import setup as s


class NameTests(unittest.TestCase):
    def test_trims_and_collapses_whitespace(self):
        self.assertEqual(s.clean_name("  Ada \t", "first name"), "Ada")
        self.assertEqual(s.clean_name(" Mary  Ann ", "first name"), "MaryAnn")

    def test_keeps_apostrophe_and_hyphen(self):
        self.assertEqual(s.clean_name("O'Brien", "last name"), "O'Brien")
        self.assertEqual(s.clean_name("Smith-Jones", "last name"), "Smith-Jones")

    def test_rejects_empty_digits_symbols_and_long(self):
        for bad in ("", "   ", "R2D2", "a@b", "-Ada", "x" * 33):
            with self.assertRaises(s.SetupError, msg=bad):
                s.clean_name(bad, "first name")


class BotUsernameTests(unittest.TestCase):
    def test_format(self):
        self.assertEqual(s.bot_username("Ada", "Lovelace", 1), "hermes_ada_lovelace_1_bot")
        self.assertEqual(s.bot_username("O'Brien", "Smith-Jones", 4), "hermes_obrien_smithjones_4_bot")

    def test_too_long(self):
        with self.assertRaises(s.SetupError):
            s.bot_username("Bartholomew", "Featherstonehaugh", 1)


class KeyTests(unittest.TestCase):
    def test_accepts_and_trims(self):
        key = "sk-or-v1-" + "a" * 40
        self.assertEqual(s.clean_openrouter_key(f"  {key}\n"), key)

    def test_rejects(self):
        for bad in ("", "sk-ant-123456789012345678", "sk-or-short", "sk-or-v1-abc def ghijklmnopqrstuv"):
            with self.assertRaises(s.SetupError, msg=bad):
                s.clean_openrouter_key(bad)


class ArgTests(unittest.TestCase):
    def test_defaults_to_deepseek_flash(self):
        self.assertEqual(s.parse_args([]).model, "deepseek/deepseek-v4.1-flash")

    def test_non_interactive_missing_value_fails(self):
        with self.assertRaises(s.SetupError):
            s.ask("First name", None, lambda v: s.clean_name(v, "first name"), interactive=False)


class ContrastTests(unittest.TestCase):
    def test_style_uses_bright_white_on_tty_and_respects_no_color(self):
        class _TTY:
            def isatty(self):
                return True

        old_no_color = s.os.environ.pop("NO_COLOR", None)
        old_term = s.os.environ.get("TERM")
        s.os.environ["TERM"] = "xterm-256color"
        try:
            styled = s._style("First name: ", s._BOLD_WHITE, stream=_TTY())
            self.assertEqual(styled, "\033[1;97mFirst name: \033[0m")
            self.assertNotIn("\033[2m", styled)

            s.os.environ["NO_COLOR"] = "1"
            self.assertEqual(s._style("First name: ", s._BOLD_WHITE, stream=_TTY()), "First name: ")
        finally:
            if old_no_color is None:
                s.os.environ.pop("NO_COLOR", None)
            else:
                s.os.environ["NO_COLOR"] = old_no_color
            if old_term is None:
                s.os.environ.pop("TERM", None)
            else:
                s.os.environ["TERM"] = old_term


if __name__ == "__main__":
    unittest.main()
