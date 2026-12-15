from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jobwatch.prompt import (
    DEFAULT_PROFILE,
    OUTPUT_RULES,
    build_prompt,
    load_profile,
)
from tests.support import job


class PromptTests(unittest.TestCase):
    def test_prompt_contains_profile_rules_and_one_line_per_job(self):
        prompt = build_prompt(
            "只接远程工作。",
            [
                job("a", "数据标注", project="A100"),
                job("b", "评测", project="A101"),
            ],
        )

        self.assertIn("只接远程工作。", prompt)
        self.assertIn(OUTPUT_RULES, prompt)
        self.assertIn("id | 项目号 | 名称 | 时薪", prompt)
        self.assertIn("a | A100 | 数据标注 | 20-30/时 | 1 | PC", prompt)
        self.assertIn("b | A101 | 评测 | 20-30/时 | 1 | PC", prompt)

    def test_empty_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            build_prompt(DEFAULT_PROFILE, [])
        with self.assertRaises(ValueError):
            build_prompt(" ", [job("a")])

    def test_default_profile_is_generic(self):
        self.assertIn("不接受", DEFAULT_PROFILE)
        self.assertIn("远程", DEFAULT_PROFILE)
        self.assertIn("竞争", DEFAULT_PROFILE)
        for marker in ("http", "www.", "@", ":", "\\", "/home/"):
            self.assertNotIn(marker, DEFAULT_PROFILE)

    def test_build_prompt_injects_only_the_caller_profile(self):
        profile = "合成档案：仅包含调用方提供的文本。"
        prompt = build_prompt(profile, [job("synthetic-1", "合成岗位")])

        self.assertEqual(prompt.count(profile), 1)
        self.assertNotIn(DEFAULT_PROFILE.splitlines()[0], prompt)
        self.assertNotIn("不接受", prompt)
        self.assertNotIn("远程", prompt)

    def test_profile_loader_reads_utf8_and_rejects_empty(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            good = root / "profile.md"
            good.write_text("通用档案", encoding="utf-8")
            empty = root / "empty.md"
            empty.write_text("  \n", encoding="utf-8")

            self.assertEqual(load_profile(good), "通用档案")
            with self.assertRaises(ValueError):
                load_profile(empty)
        self.assertEqual(load_profile(None), DEFAULT_PROFILE)

    def test_profile_loader_names_a_missing_file(self):
        missing = Path("does-not-exist-profile.md")

        with self.assertRaises(ValueError) as caught:
            load_profile(missing)

        self.assertIn("scoring profile not found", str(caught.exception))
        self.assertIn(str(missing), str(caught.exception))

    def test_profile_file_feeds_the_prompt_verbatim(self):
        profile = "求职者档案：\n- 只接远程工作。\n- 不接受线下到岗。"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "profile.md"
            path.write_text(profile + "\n", encoding="utf-8")
            loaded = load_profile(path)

        candidate = [job("a")]
        self.assertEqual(loaded, profile)
        self.assertEqual(
            build_prompt(loaded, candidate),
            build_prompt(profile, candidate),
        )


if __name__ == "__main__":
    unittest.main()
