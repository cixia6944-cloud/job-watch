from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jobwatch.cli import ConfigError, build_parser, load_config
from jobwatch.prompt import DEFAULT_PROFILE


ROOT = Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_missing_scoring_section_defaults_to_none(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                        "source": {"type": "paged_json", "base_url": ""},
                        "notify": {"channel": "email"},
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)

        self.assertEqual(config.scoring.type, "none")
        self.assertEqual(config.source_type, "paged_json")
        self.assertEqual(config.scoring.min_stars, 7)
        self.assertIsNone(config.scoring.profile_path)
        self.assertFalse(hasattr(config.scoring, "wait_timeout"))
        self.assertEqual(config.display_name, "招聘监控")
        self.assertEqual(DEFAULT_PROFILE[:4], "求职者档")

    def test_relative_paths_resolve_from_config_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "profile.md").write_text("远程优先", encoding="utf-8")
            (root / "jobs.json").write_text("[]", encoding="utf-8")
            path = root / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                        "out": ".demo",
                        "source": {
                            "type": "jsonfile",
                            "path": "jobs.json",
                        },
                        "scoring": {
                            "type": "none",
                            "profile_path": "profile.md",
                            "min_stars": 6,
                        },
                        "notify": {"channel": "stdout"},
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)
            # load_config resolves relative paths, which expands 8.3 short
            # names (e.g. C:\Users\RUNNER~1\... on Windows CI runners).
            resolved_root = root.resolve()

        self.assertEqual(config.source_path, resolved_root / "jobs.json")
        self.assertEqual(
            config.scoring.profile_path, resolved_root / "profile.md"
        )
        self.assertEqual(config.output_dir, resolved_root / ".demo")
        self.assertEqual(config.scoring.min_stars, 6)

    def test_example_config_is_offline_and_self_contained(self):
        config_path = ROOT / "examples" / "config.example.json"
        config = load_config(config_path)

        self.assertEqual(config.source_type, "jsonfile")
        self.assertEqual(config.display_name, "招聘监控")
        self.assertEqual(config.scoring.type, "none")
        self.assertEqual(config.notify_channel, "stdout")
        self.assertTrue(config.source_path.exists())
        self.assertEqual(
            config.source_path.name,
            "sample_listings.json",
        )
        self.assertFalse(config.digest.enabled)

    def test_display_name_is_configurable_and_must_not_be_blank(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            payload = {
                "keywords": ["数据"],
                "default_threshold": 25,
                "snapshot_retention": 30,
                "display_name": "  测试站  ",
                "source": {"type": "jsonfile", "path": "jobs.json"},
            }
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(load_config(path).display_name, "测试站")

            payload["display_name"] = "   "
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(
                ConfigError,
                "display_name must be a non-empty string",
            ):
                load_config(path)

    def test_parser_help_uses_neutral_listing_endpoint_text(self):
        help_text = build_parser().format_help()

        self.assertIn("source listing endpoint", help_text)
        self.assertIn("override config source.type", help_text)

    def test_email_credentials_path_resolves_from_config_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                        "notify": {
                            "channel": "email",
                            "email": {
                                "credentials_path": "secrets/smtp.toml",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)

        self.assertEqual(
            config.notify_email.credentials_path,
            (root / "secrets" / "smtp.toml").resolve(),
        )

    def test_email_credentials_path_accepts_null(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                        "notify": {
                            "channel": "email",
                            "email": {"credentials_path": None},
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)

        self.assertIsNone(config.notify_email.credentials_path)

    def test_invalid_source_base_url_is_rejected(self):
        for value in (
            "file:///etc/passwd",
            "ftp://example.com/api",
            "javascript:alert(1)",
            "https://",
            "http:///path",
            "/api/list",
            "api/list",
        ):
            with self.subTest(value=value):
                with tempfile.TemporaryDirectory() as temp:
                    path = Path(temp) / "config.json"
                    path.write_text(
                        json.dumps(
                            {
                                "keywords": ["数据"],
                                "default_threshold": 25,
                                "snapshot_retention": 30,
                                "source": {
                                    "type": "paged_json",
                                    "base_url": value,
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(
                        ConfigError,
                        "source.base_url must be an absolute",
                    ):
                        load_config(path)

    def test_invalid_scoring_base_url_is_rejected(self):
        for value in (
            "file:///etc/passwd",
            "ftp://example.com/v1",
            "javascript:alert(1)",
            "https://",
            "/v1",
            "v1/chat",
        ):
            with self.subTest(value=value):
                with tempfile.TemporaryDirectory() as temp:
                    path = Path(temp) / "config.json"
                    path.write_text(
                        json.dumps(
                            {
                                "keywords": ["数据"],
                                "default_threshold": 25,
                                "snapshot_retention": 30,
                                "scoring": {
                                    "type": "openai",
                                    "base_url": value,
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(
                        ConfigError,
                        "scoring.base_url must be an absolute",
                    ):
                        load_config(path)

    def test_unknown_scoring_keys_are_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                        "scoring": {
                            "type": "none",
                            "wait_timeout": "5m",
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)

        self.assertEqual(config.scoring.type, "none")
        self.assertFalse(hasattr(config.scoring, "wait_timeout"))


if __name__ == "__main__":
    unittest.main()
