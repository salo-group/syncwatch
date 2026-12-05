import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from account_origin import stage


class AccountOriginTests(unittest.TestCase):
    def test_only_explicit_account_origin_is_staged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage(root, None)
            self.assertEqual(list(root.iterdir()), [])
            stage(root, "https://accounts.example.test:8443")
            profile = root / "AccountServiceOrigin.txt"
            self.assertEqual(profile.read_bytes(), b"https://accounts.example.test:8443\n")
            with self.assertRaises(FileExistsError):
                stage(root, "https://different.example.test")
            self.assertEqual(profile.read_bytes(), b"https://accounts.example.test:8443\n")

    def test_invalid_or_non_https_input_does_not_create_a_profile(self):
        values = (
            "", "http://127.0.0.1:8788", "https://accounts.example.test/oauth",
            "https://accounts.example.test?query", "https://accounts.example.test#fragment",
            "https://person@accounts.example.test", "https://invalid-.example.test",
            "https://accounts.example.test:0", "https://accounts.example.test:65536",
            "https://accounts.example.test\nhttps://second.example.test",
            "https://" + "a" * 250 + ".test",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for value in values:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    stage(root, value)
            self.assertEqual(list(root.iterdir()), [])
