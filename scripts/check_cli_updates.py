"""Run with PYTHONPATH=backend python scripts/check_cli_updates.py."""

import io
import json
import unittest
from unittest.mock import patch

from hxscope import updates


class Terminal(io.StringIO):
    def isatty(self):
        return True


class UpdateChecks(unittest.TestCase):
    def test_selects_newer_verified_wheel(self):
        filename = "hxscope-0.1.10-py3-none-any.whl"
        url = "https://files.pythonhosted.org/packages/" + filename
        data = {"info": {"version": "0.1.10"}, "urls": [
            {"filename": filename, "url": url, "digests": {"sha256": "c" * 64}}
        ]}
        with patch.object(updates, "__version__", "0.1.9"), patch.object(
            updates, "urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps(data).encode())
        ):
            self.assertEqual(updates._latest(), ("0.1.10", url + "#sha256=" + "c" * 64))
            data["urls"][0]["url"] = "https://example.org/" + filename
            with self.assertRaises(ValueError):
                updates._latest()
            data["info"]["version"] = "0.1.8"
            self.assertIsNone(updates._latest())

    def test_piped_input_does_not_check(self):
        with patch("sys.stdin", io.StringIO("yes\n")), patch.object(updates, "_latest") as lookup:
            self.assertEqual(updates.check(), 0)
            lookup.assert_not_called()

    def test_interactive_consent(self):
        with patch("sys.stdin", Terminal("\ny\n")), patch("sys.stderr", Terminal()), patch("sys.stdout", Terminal()), \
             patch.object(updates, "_installed", return_value=True), \
             patch.object(updates, "_latest", return_value=("0.1.10", "wheel")), \
             patch.object(updates, "_install", return_value=True) as install:
            self.assertEqual(updates.check(manual=True, check_only=True), 0)
            self.assertEqual(updates.check(manual=True), 0)
            install.assert_not_called()
            self.assertEqual(updates.check(manual=True), 0)
            install.assert_called_once_with("wheel")


if __name__ == "__main__":
    unittest.main()
