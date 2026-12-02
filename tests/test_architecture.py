from __future__ import annotations

import inspect
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from jobwatch import api
from jobwatch.api import FetchResult
from jobwatch.cli import (
    Config,
    build_parser,
    main,
    resolve_base_url,
    run,
)
from jobwatch.mailer import Credentials
from jobwatch.model import Job
from jobwatch.notify import EmailNotifier, Notifier, get_notifier
from jobwatch.scoring import ScoredCandidate
from jobwatch.sources import EliteAISource, get_source
from tests.support import RUN_AT, job


def eliteai_record(recruitment_id: str = "one") -> dict:
    return {
        "recruitmentId": recruitment_id,
        "recruitmentName": "数据标注项目",
        "recruitmentStatus": "RUNNING",
        "projectDisplayId": "A" + recruitment_id,
        "hourlyRateMin": 20.0,
        "hourlyRateMax": 30.0,
        "workDevices": ["PC"],
        "domains": ["数据"],
        "applicationCount": 1,
    }


class FakeSMTP:
    def __init__(self) -> None:
        self.login_calls: list[tuple[str, str]] = []
        self.send_calls: list[tuple[str, list[str], bytes]] = []
        self.quit_calls = 0

    def login(self, user: str, password: str) -> None:
        self.login_calls.append((user, password))

    def sendmail(
        self,
        sender: str,
        recipients: list[str],
        data: bytes,
    ) -> dict:
        self.send_calls.append((sender, recipients, data))
        return {}

    def quit(self) -> None:
        self.quit_calls += 1


class SourceRegistryTests(unittest.TestCase):
    def test_get_source_returns_eliteai_source(self):
        source = get_source(
            "eliteai",
            base_url="https://listing.test/api/search",
        )

        self.assertIsInstance(source, EliteAISource)
        self.assertEqual(source.name, "eliteai")

    def test_unknown_source_error_lists_available_names(self):
        with self.assertRaises(ValueError) as caught:
            get_source("missing", base_url="https://listing.test/api")

        message = str(caught.exception)
        self.assertIn("unknown source 'missing'", message)
        self.assertIn("eliteai", message)
        self.assertIn("jsonfile", message)

    def test_source_maps_fetch_result_records_to_jobs(self):
        expected = eliteai_record()
        source = EliteAISource("https://listing.test/api")
        with patch(
            "jobwatch.sources.api.fetch_all",
            return_value=FetchResult([expected], 1, 1),
        ) as fetch:
            jobs = source.fetch_all()

        self.assertEqual(len(jobs), 1)
        self.assertIsInstance(jobs[0], Job)
        self.assertEqual(jobs[0].id, "one")
        self.assertEqual(jobs[0].title, "数据标注项目")
        self.assertEqual(jobs[0].raw, expected)
        self.assertEqual(
            fetch.call_args.kwargs["base_url"],
            "https://listing.test/api",
        )


class BaseUrlResolutionTests(unittest.TestCase):
    def _config(self, base_url: str = "") -> Config:
        return Config(
            keywords=("数据",),
            default_threshold=25,
            snapshot_retention=30,
            source_base_url=base_url,
        )

    def test_cli_beats_environment_and_config(self):
        args = build_parser().parse_args(
            ["--base-url", "https://cli.test/api"]
        )

        resolved = resolve_base_url(
            args,
            self._config("https://config.test/api"),
            env={"JOBWATCH_BASE_URL": "https://env.test/api"},
        )

        self.assertEqual(resolved, "https://cli.test/api")

    def test_environment_beats_config(self):
        args = build_parser().parse_args([])

        resolved = resolve_base_url(
            args,
            self._config("https://config.test/api"),
            env={"JOBWATCH_BASE_URL": "https://env.test/api"},
        )

        self.assertEqual(resolved, "https://env.test/api")

    def test_config_is_the_fallback(self):
        args = build_parser().parse_args([])

        resolved = resolve_base_url(
            args,
            self._config("https://config.test/api"),
            env={},
        )

        self.assertEqual(resolved, "https://config.test/api")

    def test_all_blank_exits_2_and_writes_run_log(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path = root / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "keywords": ["数据"],
                        "default_threshold": 25,
                        "snapshot_retention": 30,
                        "source": {"type": "eliteai", "base_url": ""},
                        "notify": {"channel": "email"},
                    }
                ),
                encoding="utf-8",
            )
            output = io.StringIO()
            error = io.StringIO()
            with patch.dict(
                os.environ,
                {"JOBWATCH_BASE_URL": ""},
            ):
                with redirect_stdout(output), redirect_stderr(error):
                    code = main(
                        [
                            "--config",
                            str(config_path),
                            "--out",
                            str(root),
                        ]
                    )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 2)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("base_url", error.getvalue())
        self.assertIn(
            "请设置 source.base_url 或环境变量 "
            "JOBWATCH_BASE_URL 指向招募列表接口",
            error.getvalue(),
        )
        self.assertIn("error=config:", log)
        self.assertIn("base_url", log)


class NotifierTests(unittest.TestCase):
    def test_cli_sends_through_registered_notifier(self):
        class RecordingNotifier(Notifier):
            name = "recording"

            def __init__(self):
                self.calls = []

            def send(self, items, run_at):
                self.calls.append((list(items), run_at))

        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = build_parser().parse_args(
                [
                    "--out",
                    str(root),
                    "--report",
                    str(root / "report.html"),
                ]
            )
            config = Config(
                keywords=("数据",),
                default_threshold=25,
                snapshot_retention=30,
            )

            def agent(prompt):
                return json.dumps(
                    [
                        {
                            "id": "one",
                            "stars": 9,
                            "reason": "匹配",
                        }
                    ]
                )

            with patch(
                "jobwatch.cli.get_notifier",
                return_value=notifier,
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(
                    io.StringIO()
                ):
                    code = run(
                        args,
                        config,
                        fetcher=lambda: [job("one")],
                        now=RUN_AT,
                        agent=agent,
                    )

        self.assertEqual(code, 0)
        self.assertEqual(len(notifier.calls), 1)
        items, run_at = notifier.calls[0]
        self.assertEqual(run_at, RUN_AT)
        self.assertEqual([item.id for item in items], ["one"])

    def test_email_notifier_uses_injected_smtp(self):
        smtp = FakeSMTP()
        attempts = []

        def factory(host, port, *, timeout, context):
            attempts.append((host, port, timeout))
            return smtp

        notifier = EmailNotifier(
            credentials=Credentials("me@example.com", "app-password"),
            display_name="EliteAI",
            smtp_factory=factory,
            sleep=lambda seconds: None,
        )
        item = ScoredCandidate(job("one"), 9, "匹配")

        notifier.send([item], RUN_AT)

        self.assertEqual(attempts, [("smtp.gmail.com", 465, 30.0)])
        self.assertEqual(len(smtp.login_calls), 1)
        self.assertEqual(len(smtp.send_calls), 1)
        self.assertIn(b"EliteAI", smtp.send_calls[0][2])
        self.assertEqual(smtp.quit_calls, 1)

    def test_unknown_notifier_error_lists_available_names(self):
        with self.assertRaises(ValueError) as caught:
            get_notifier("telegram")

        message = str(caught.exception)
        self.assertIn("unknown notifier 'telegram'", message)
        self.assertIn("email", message)
        self.assertIn("stdout", message)


class ApiSourceTests(unittest.TestCase):
    def test_api_has_no_hard_coded_site_domain(self):
        source = inspect.getsource(api)

        self.assertNotIn("appen.com.cn", source)
        self.assertNotIn("API_URL", source)


if __name__ == "__main__":
    unittest.main()
