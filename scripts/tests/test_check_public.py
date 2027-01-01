"""Tests for scripts/check_public.py. Sample leaks are assembled so this file passes the scan."""
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import check_public  # noqa: E402


def repo(files: dict[str, str]) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        return check_public.find_problems(root)


class TestFindProblems(unittest.TestCase):
    def test_flags_home_folder_paths_with_file_and_line(self):
        for path in ("/Use" "rs/alice/x", "/ho" "me/alice/x", "C:\\Use" "rs\\alice\\x", "C:\\\\Use" "rs\\\\alice"):
            problems = repo({"a.md": f"ok\nsee {path}\n"})
            self.assertEqual(len(problems), 1, path)
            self.assertTrue(problems[0].startswith("a.md:2: "), problems[0])

    def test_allows_placeholder_home_folders(self):
        text = "/Use" "rs/<you>/x C:\\Use" "rs\\Test\\AppData /ho" "me/runner/work"
        self.assertEqual(repo({"a.md": text}), [])

    def test_flags_personal_email_but_not_service_addresses(self):
        self.assertEqual(len(repo({"a.md": "alice@" "gmail.com"})), 1)
        self.assertEqual(len(repo({"a.md": "alice@" "icloud.com"})), 1)
        self.assertEqual(repo({"a.md": "noreply@anthropic.com git@github.com"}), [])

    def test_flags_database_and_cad_files_outside_test_fixtures(self):
        self.assertEqual(len(repo({"parts/bracket.STEP": "x"})), 1)
        self.assertEqual(len(repo({"data.sqlite": "x"})), 1)
        self.assertEqual(repo({"srv/tests/fixtures/synth/a.step": "x"}), [])

    def test_ignores_gitignored_files(self):
        self.assertEqual(repo({".gitignore": "local.txt\n", "local.txt": "alice@" "gmail.com"}), [])


if __name__ == "__main__":
    unittest.main()
