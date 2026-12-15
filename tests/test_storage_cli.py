from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from jobwatch.cli import Config, build_parser, main, run
from jobwatch.storage import (
    SNAPSHOT_NAME_RE,
    latest_snapshot,
    write_snapshot,
)
from tests.support import job


def make_args(root: Path, *extra: str):
    return build_parser().parse_args(
        [
            "--out",
            str(root),
            "--report",
            str(root / "report.html"),
            *extra,
        ]
    )


class StorageTests(unittest.TestCase):
    def test_retention_keeps_latest_thirty_snapshots_and_readable_csv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            start = datetime(2026, 11, 20, tzinfo=timezone.utc)
            for index in range(31):
                write_snapshot(
                    root,
                    [job(f"id-{index:02d}", f"数据项目 {index}")],
                    start + timedelta(microseconds=index),
                    retention=30,
                )

            json_files = sorted(
                path for path in (root / "snapshots").iterdir()
                if SNAPSHOT_NAME_RE.match(path.name)
            )
            self.assertEqual(len(json_files), 30)
            self.assertNotIn("id-00", json_files[0].read_text(encoding="utf-8"))
            self.assertIn("id-30", json_files[-1].read_text(encoding="utf-8"))
            latest = latest_snapshot(root / "snapshots")
            self.assertEqual(json_files[-1], latest.path)
            self.assertEqual(latest.jobs[0].id, "id-30")

            csv_text = (root / "latest.csv").read_text(encoding="utf-8-sig")
            self.assertIn("id,title", csv_text)
            self.assertIn("id-30", csv_text)
            self.assertIn("数据项目 30", csv_text)


class CliTests(unittest.TestCase):
    def test_missing_config_exits_2_and_logs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            error = io.StringIO()
            with redirect_stderr(error):
                code = main(
                    [
                        "--config",
                        str(root / "missing.json"),
                        "--out",
                        str(root),
                    ]
                )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 2)
        self.assertIn("config file not found", error.getvalue())
        self.assertIn("error=config:", log)

    def test_fetch_only_fetches_but_writes_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path = root / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                    }
                ),
                encoding="utf-8",
            )
            output = io.StringIO()

            class FakeSource:
                def fetch_all(self):
                    return [job("one")]

            with patch(
                "jobwatch.cli.get_source",
                return_value=FakeSource(),
            ):
                with redirect_stdout(output):
                    code = main(
                        [
                            "--config",
                            str(config_path),
                            "--fetch-only",
                            "--base-url",
                            "https://listing.test/api",
                            "--out",
                            str(root),
                            "--report",
                            str(root / "report.html"),
                        ]
                    )

            self.assertEqual(code, 0)
            self.assertEqual(
                output.getvalue(),
                "fetched=1\ntotal_elements=1\npages=1\n",
            )
            self.assertEqual(list(root.rglob("*")), [config_path])

    def test_sharp_drop_refuses_all_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            start = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
            write_snapshot(
                root,
                [job(f"old-{index}") for index in range(10)],
                start,
                retention=30,
            )
            before_files = sorted(
                path.relative_to(root) for path in root.rglob("*")
                if path.is_file()
            )
            before_csv = (root / "latest.csv").read_bytes()
            config = Config(
                keywords=("数据",),
                default_threshold=25,
                snapshot_retention=30,
            )
            args = make_args(root, "--no-score")
            output = io.StringIO()
            error = io.StringIO()

            with redirect_stdout(output), redirect_stderr(error):
                code = run(
                    args,
                    config,
                    fetcher=lambda: [
                        job(f"new-{index}") for index in range(4)
                    ],
                    now=start + timedelta(hours=1),
                )

            self.assertEqual(code, 3)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("sanity check failed", error.getvalue())
            self.assertIn("less than half", error.getvalue())
            self.assertFalse((root / "changes").exists())
            self.assertFalse((root / "report.html").exists())
            after_files = sorted(
                path.relative_to(root) for path in root.rglob("*")
                if path.is_file()
            )
            new_files = [
                path for path in after_files if path not in before_files
            ]
            self.assertEqual(new_files, [Path("run.log")])
            log = (root / "run.log").read_text(encoding="utf-8")
            self.assertIn("error=sanity:", log)
            self.assertIn("total=4", log)
            self.assertEqual(
                before_csv, (root / "latest.csv").read_bytes()
            )

    def test_force_continues_after_sharp_drop(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            start = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
            write_snapshot(
                root,
                [job(f"old-{index}") for index in range(10)],
                start,
                retention=30,
            )
            config = Config(
                keywords=("数据",),
                default_threshold=25,
                snapshot_retention=30,
            )
            args = make_args(root, "--force", "--no-score")
            output = io.StringIO()
            error = io.StringIO()

            with redirect_stdout(output), redirect_stderr(error):
                code = run(
                    args,
                    config,
                    fetcher=lambda: [job("new-0")],
                    now=start + timedelta(hours=1),
                )

            self.assertEqual(code, 0)
            self.assertIn("warning:", error.getvalue())
            self.assertIn("SUMMARY added=1", output.getvalue())
            self.assertEqual(len(list((root / "changes").glob("*.json"))), 1)
            self.assertTrue((root / "report.html").exists())

    def test_second_identical_run_prints_no_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = Config(
                keywords=("数据",),
                default_threshold=25,
                snapshot_retention=30,
            )
            args = make_args(root, "--no-score")
            records = [job("one"), job("two")]

            first_output = io.StringIO()
            with redirect_stdout(first_output):
                first_code = run(
                    args,
                    config,
                    fetcher=lambda: records,
                    now=datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc),
                )
            second_output = io.StringIO()
            with redirect_stdout(second_output):
                second_code = run(
                    args,
                    config,
                    fetcher=lambda: records,
                    now=datetime(2026, 11, 20, 12, 5, tzinfo=timezone.utc),
                )

            self.assertEqual(first_code, 0)
            self.assertIn("SUMMARY added=2", first_output.getvalue())
            self.assertEqual(second_code, 0)
            self.assertEqual(
                second_output.getvalue(),
                "SUMMARY added=0 gone=0 status=0 matched=0 total=2\n",
            )

            changes_path = sorted((root / "changes").glob("*.json"))[-1]
            changes = json.loads(
                changes_path.read_text(encoding="utf-8")
            )
            self.assertEqual(changes["added"], [])
            self.assertEqual(changes["gone"], [])
            self.assertEqual(changes["statusChanged"], [])
            self.assertEqual(changes["total"], 2)
            self.assertTrue((root / "report.html").exists())


if __name__ == "__main__":
    unittest.main()
