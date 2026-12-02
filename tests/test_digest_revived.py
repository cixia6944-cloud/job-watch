from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path

from jobwatch.changes import StatusChange
from jobwatch.cli import Config, DigestConfig, build_parser, run
from jobwatch.mailer import build_digest_email, build_email, plain_body
from jobwatch.notify import Notifier
from jobwatch.recommend import (
    select_digest_candidates,
    select_notification_candidates,
)
from jobwatch.scoring import ScoredCandidate, score_candidates
from jobwatch.storage import write_snapshot
from tests.support import RUN_AT, change, job


DIGEST_DAY = date(2026, 11, 28)


def record(job_id: str, name: str = "数据标注项目", **kwargs):
    return job(job_id, name, **kwargs)


def score_reply(*items: tuple[str, int]) -> str:
    return json.dumps(
        [
            {
                "id": job_id,
                "stars": stars,
                "reason": "匹配",
            }
            for job_id, stars in items
        ],
        ensure_ascii=False,
    )


class FakeAgent:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.calls.append(prompt)
        index = min(len(self.calls) - 1, len(self.replies) - 1)
        reply = self.replies[index]
        if isinstance(reply, BaseException):
            raise reply
        return reply


class RecordingNotifier(Notifier):
    name = "recording"

    def __init__(self) -> None:
        self.sent: list[list[ScoredCandidate]] = []
        self.digests: list[list[ScoredCandidate]] = []

    def send(self, items, run_at):
        self.sent.append(list(items))

    def send_digest(self, items, run_at):
        self.digests.append(list(items))


class RevivedCandidateTests(unittest.TestCase):
    def _args(self, root: Path, *extra: str):
        return build_parser().parse_args(
            [
                "--out",
                str(root),
                "--report",
                str(root / "report.html"),
                *extra,
            ]
        )

    def test_only_status_changed_to_running_is_scored(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            start = RUN_AT - timedelta(hours=1)
            write_snapshot(
                root,
                [
                    record("revived", "数据复活项目", status="PAUSE"),
                    record("closed", "数据关闭项目", status="PAUSE"),
                ],
                start,
                retention=30,
            )
            current = [
                record("revived", "数据复活项目", status="RUNNING"),
                record("closed", "数据关闭项目", status="COMPLETED"),
            ]
            config = Config(
                keywords=("数据",),
                default_threshold=25,
                snapshot_retention=30,
                digest=DigestConfig(enabled=False),
            )
            args = self._args(root)
            agent = FakeAgent([score_reply(("revived", 9))])
            sent = []

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    config,
                    fetcher=lambda: current,
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    mailer=sent.append,
                )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(len(agent.calls), 1)
        self.assertIn("revived", agent.calls[0])
        self.assertNotIn("closed", agent.calls[0])
        self.assertEqual(len(sent), 1)
        self.assertIn("恢复开放", plain_body(sent[0]))
        self.assertIn("revived=1", log)

    def test_same_id_in_added_and_status_changed_is_scored_once(self):
        item = record("duplicate")
        result = change(
            added=(item,),
            status_changed=(
                StatusChange(
                    "duplicate",
                    "数据标注项目",
                    "PAUSE",
                    "RUNNING",
                ),
            ),
            total=1,
        )

        selected = select_notification_candidates(
            [item],
            result,
            ["数据"],
            25,
        )
        agent = FakeAgent([score_reply(("duplicate", 9))])
        scored = score_candidates(
            [candidate.job for candidate in selected],
            agent,
            origins={candidate.id: candidate.origin for candidate in selected},
        )

        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].origin, "new")
        self.assertEqual(len(scored), 1)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(
            agent.calls[0].count("duplicate | Aduplicate |"),
            1,
        )


class DigestSelectionTests(unittest.TestCase):
    def test_min_rate_and_max_applicants_boundaries(self):
        records = [
            record("rate-eq", rate_max=50.0, applications=0),
            record("apps-edge", rate_max=80.0, applications=99),
            record("rate-low", rate_max=49.99, applications=1),
            record("apps-eq", rate_max=80.0, applications=100),
            record("apps-high", rate_max=80.0, applications=101),
            record("paused", status="PAUSE", rate_max=80.0, applications=1),
            record(
                "app-only",
                rate_max=80.0,
                applications=1,
                devices=("APP",),
            ),
        ]

        selected = select_digest_candidates(records, 50, 100)

        self.assertEqual(
            [item.id for item in selected],
            ["rate-eq", "apps-edge"],
        )

    def test_digest_email_fields_and_application_order(self):
        crowded = record(
            "late",
            "后到项目",
            rate_max=80.0,
            applications=9,
            devices=("PC", "iPad"),
            tags=("数据", "评测"),
        )
        quiet = record(
            "early",
            "先到项目",
            rate_max=60.0,
            applications=2,
            devices=("PC",),
            tags=("数据",),
        )

        message = build_digest_email(
            [
                ScoredCandidate(crowded, 7, "岗位匹配"),
                ScoredCandidate(quiet, 9, "竞争很小"),
            ],
            run_at=RUN_AT,
        )
        text = plain_body(message)
        html_part = message.get_body(preferencelist=("html",))
        self.assertIsNotNone(html_part)
        html_body = html_part.get_content()

        self.assertEqual(
            message["Subject"],
            "招聘监控 低竞争机会 2 条（日报）",
        )
        self.assertLess(text.index("先到项目"), text.index("后到项目"))
        for expected in (
            "名称",
            "项目号",
            "时薪区间",
            "申请人数",
            "设备",
            "领域",
            "Aearly",
            "先到项目",
            "20-60/时",
            "PC",
            "数据",
            "星级",
            "9/10",
            "打分理由",
            "竞争很小",
        ):
            self.assertIn(expected, text)
            self.assertIn(expected, html_body)


class DigestFlowTests(unittest.TestCase):
    def _args(self, root: Path, *extra: str):
        return build_parser().parse_args(
            [
                "--out",
                str(root),
                "--report",
                str(root / "report.html"),
                *extra,
            ]
        )

    def _config(self) -> Config:
        return Config(
            keywords=("数据",),
            default_threshold=25,
            snapshot_retention=30,
            display_name="EliteAI",
            digest=DigestConfig(
                enabled=True,
                min_rate=50,
                max_applicants=100,
            ),
        )

    def _seed_same_snapshot(self, root: Path, items: list) -> None:
        write_snapshot(root, items, RUN_AT - timedelta(hours=1), retention=30)

    def test_digest_is_sent_once_per_local_day(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            items = [record("quiet", rate_max=80.0, applications=3)]
            self._seed_same_snapshot(root, items)
            args = self._args(root)
            notifier = RecordingNotifier()
            agent = FakeAgent([score_reply(("quiet", 8))])

            first_out = io.StringIO()
            with redirect_stdout(first_out), redirect_stderr(io.StringIO()):
                first_code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    digest_notifier=notifier,
                )
            state = json.loads(
                (root / "state.json").read_text(encoding="utf-8")
            )
            second_out = io.StringIO()
            with redirect_stdout(second_out), redirect_stderr(io.StringIO()):
                second_code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    digest_notifier=notifier,
                )
            log_lines = (root / "run.log").read_text(
                encoding="utf-8"
            ).splitlines()

        self.assertEqual(first_code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(state["last_digest_date"], "2026-11-28")
        self.assertEqual(notifier.sent, [])
        self.assertEqual(len(notifier.digests), 1)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(notifier.digests[0][0].stars, 8)
        self.assertIn("digest=yes", log_lines[0])
        self.assertIn("digest=skip", log_lines[1])
        self.assertNotIn("EliteAI 低竞争机会", second_out.getvalue())

    def test_high_star_and_digest_send_separate_emails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            items = [record("hot", rate_max=80.0, applications=3)]
            args = self._args(root)
            notifier = RecordingNotifier()
            sent = []
            agent = FakeAgent([score_reply(("hot", 9))])

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    mailer=sent.append,
                    digest_notifier=notifier,
                )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["Subject"], "EliteAI 高星招募 1 条")
        self.assertEqual(len(notifier.digests), 1)
        self.assertEqual(
            [item.id for item in notifier.digests[0]],
            ["hot"],
        )
        self.assertIn(
            "星级：9/10",
            plain_body(
                build_digest_email(
                    notifier.digests[0],
                    run_at=RUN_AT,
                )
            ),
        )
        self.assertIn("sent=yes", log)
        self.assertIn("digest=yes", log)

    def test_digest_only_includes_candidates_at_min_stars(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            low = record("six", "六星项目", rate_max=80.0, applications=3)
            high = record("seven", "七星项目", rate_max=80.0, applications=4)
            items = [low, high]
            self._seed_same_snapshot(root, items)
            args = self._args(root)
            notifier = RecordingNotifier()
            sent = []
            agent = FakeAgent(
                [score_reply(("six", 6), ("seven", 7))]
            )

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    mailer=sent.append,
                    digest_notifier=notifier,
                )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(sent, [])
        self.assertEqual(len(notifier.digests), 1)
        digest_items = notifier.digests[0]
        self.assertEqual(
            [item.id for item in digest_items],
            ["seven"],
        )
        self.assertEqual(digest_items[0].stars, 7)
        digest_text = plain_body(
            build_digest_email(digest_items, run_at=RUN_AT)
        )
        self.assertIn("七星项目", digest_text)
        self.assertNotIn("六星项目", digest_text)
        self.assertIn("星级：7/10", digest_text)
        self.assertIn("打分理由：匹配", digest_text)
        self.assertIn("scores=six:6,seven:7", log)
        self.assertIn("digest=yes", log)

    def test_overlap_between_pools_is_scored_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = record("overlap", rate_max=80.0, applications=3)
            args = self._args(root)
            notifier = RecordingNotifier()
            sent = []
            agent = FakeAgent([score_reply(("overlap", 9))])

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    self._config(),
                    fetcher=lambda: [item],
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    mailer=sent.append,
                    digest_notifier=notifier,
                )
            prompt = agent.calls[0]

        self.assertEqual(code, 0)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(prompt.count("overlap | Aoverlap |"), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(notifier.digests), 1)

    def test_digest_pool_below_min_stars_sends_no_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            items = [
                record(
                    "digest-low",
                    "低星日报项目",
                    rate_max=80.0,
                    applications=3,
                )
            ]
            self._seed_same_snapshot(root, items)
            args = self._args(root)
            notifier = RecordingNotifier()
            agent = FakeAgent([score_reply(("digest-low", 6))])

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    digest_notifier=notifier,
                )
            state_path = root / "state.json"
            state = (
                json.loads(state_path.read_text(encoding="utf-8"))
                if state_path.exists()
                else {}
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(notifier.digests, [])
        self.assertNotIn("last_digest_date", state)
        self.assertIn("scores=digest-low:6", log)
        self.assertIn("digest=no", log)
        self.assertIn("sent=no", log)

    def test_no_score_skips_scoring_and_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            items = [
                record("quiet", rate_max=80.0, applications=3)
            ]
            self._seed_same_snapshot(root, items)
            args = self._args(root, "--no-score")
            notifier = RecordingNotifier()
            agent = FakeAgent([score_reply(("quiet", 9))])

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    agent=agent,
                    digest_notifier=notifier,
                )
            state_path = root / "state.json"
            state = (
                json.loads(state_path.read_text(encoding="utf-8"))
                if state_path.exists()
                else {}
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(agent.calls, [])
        self.assertEqual(notifier.digests, [])
        self.assertNotIn("last_digest_date", state)
        self.assertIn("scores=-", log)
        self.assertIn("digest=no", log)

    def test_no_digest_flag_never_calls_digest_notifier(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            items = [record("quiet", rate_max=80.0, applications=3)]
            self._seed_same_snapshot(root, items)
            args = self._args(root, "--no-digest")
            notifier = RecordingNotifier()

            with redirect_stdout(io.StringIO()), redirect_stderr(
                io.StringIO()
            ):
                code = run(
                    args,
                    self._config(),
                    fetcher=lambda: list(items),
                    now=RUN_AT,
                    today=DIGEST_DAY,
                    digest_notifier=notifier,
                )
            log = (root / "run.log").read_text(encoding="utf-8")
            state_exists = (root / "state.json").exists()

        self.assertEqual(code, 0)
        self.assertEqual(notifier.sent, [])
        self.assertEqual(notifier.digests, [])
        self.assertIn("digest=skip", log)
        self.assertFalse(state_exists)

    def test_dry_run_prints_digest_without_writing_date(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            items = [record("quiet", rate_max=80.0, applications=3)]
            self._seed_same_snapshot(root, items)
            args = self._args(root, "--dry-run")
            notifier = RecordingNotifier()
            agent = FakeAgent([score_reply(("quiet", 8))])

            outputs = []
            for _ in range(2):
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(io.StringIO()):
                    code = run(
                        args,
                        self._config(),
                        fetcher=lambda: list(items),
                        now=RUN_AT,
                        today=DIGEST_DAY,
                        agent=agent,
                        digest_notifier=notifier,
                    )
                outputs.append(output.getvalue())
            state_path = root / "state.json"
            state = (
                json.loads(state_path.read_text(encoding="utf-8"))
                if state_path.exists()
                else {}
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(notifier.digests, [])
        self.assertNotIn("last_digest_date", state)
        for output in outputs:
            self.assertIn("EliteAI 低竞争机会 1 条（日报）", output)
            self.assertIn("星级：8/10", output)
            self.assertIn("打分理由：匹配", output)
            self.assertIn("[dry-run] digest not sent", output)
        self.assertIn("digest=no", log)


class EmailOriginLabelTests(unittest.TestCase):
    def test_email_contains_new_and_revived_labels(self):
        items = [
            ScoredCandidate(record("new"), 9, "匹配"),
            ScoredCandidate(
                record("revived"),
                8,
                "恢复",
                origin="revived",
            ),
        ]

        message = build_email(items, run_at=RUN_AT)
        text = plain_body(message)
        html_part = message.get_body(preferencelist=("html",))
        self.assertIsNotNone(html_part)
        html_body = html_part.get_content()

        self.assertIn("来源：新增", text)
        self.assertIn("来源：恢复开放", text)
        self.assertIn("来源", html_body)
        self.assertIn("新增", html_body)
        self.assertIn("恢复开放", html_body)


if __name__ == "__main__":
    unittest.main()
