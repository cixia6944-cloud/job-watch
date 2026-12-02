from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from jobwatch.cli import Config, build_parser, run
from jobwatch.mailer import (
    Credentials,
    GmailMailer,
    MailError,
    build_email,
    load_credentials,
    plain_body,
)
from jobwatch.scoring import (
    ScoreError,
    ScoreParseError,
    ScoredCandidate,
    build_scoring_prompt,
    filter_high_stars,
    parse_scores,
    score_candidates,
)
from jobwatch.notify import EmailNotifier, StdoutNotifier
from jobwatch.scorers.alma import (
    AlmaScorer,
    AlmaThreadAgent,
    extract_reply,
    parse_thread_id,
)
from tests.support import RUN_AT, job


def record(job_id: str, name: str = "数据标注项目", **kwargs):
    return job(job_id, name, **kwargs)


def score_reply(*items: tuple[str, int, str]) -> str:
    return json.dumps(
        [
            {
                "id": job_id,
                "stars": stars,
                "reason": reason,
            }
            for job_id, stars, reason in items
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


class ScoreParsingTests(unittest.TestCase):
    def test_bare_json(self):
        scores = parse_scores(
            '[{"id":"a","stars":7,"reason":"匹配"}]',
            ["a"],
        )
        self.assertEqual(scores["a"].stars, 7)

    def test_recruitment_id_is_used_when_id_is_absent(self):
        scores = parse_scores(
            '[{"recruitmentId":"a","stars":7,"reason":"匹配"}]',
            ["a"],
        )
        self.assertEqual(scores["a"].stars, 7)

    def test_conflicting_id_and_recruitment_id_is_a_parse_error(self):
        with self.assertRaisesRegex(ScoreParseError, "conflicting"):
            parse_scores(
                '[{"id":"a","recruitmentId":"b","stars":7,'
                '"reason":"冲突"}]',
                ["a"],
            )

    def test_fenced_json(self):
        reply = (
            "```json\n"
            '[{"id":"a","stars":8,"reason":"合适"}]\n'
            "```"
        )
        scores = parse_scores(reply, ["a"])
        self.assertEqual(scores["a"].stars, 8)

    def test_prose_around_json(self):
        reply = (
            "我评估如下：\n"
            '[{"id":"a","stars":6,"reason":"一般"}]\n'
            "以上，请查收。"
        )
        scores = parse_scores(reply, ["a"])
        self.assertEqual(scores["a"].stars, 6)

    def test_missing_stars_is_a_parse_error(self):
        with self.assertRaises(ScoreParseError):
            parse_scores(
                '[{"id":"a","reason":"缺少星级"}]',
                ["a"],
            )

    def test_non_integer_or_bool_stars_are_parse_errors(self):
        for stars in (7.5, "7", True, None):
            with self.subTest(stars=stars):
                with self.assertRaises(ScoreParseError):
                    parse_scores(
                        json.dumps(
                            [
                                {
                                    "id": "a",
                                    "stars": stars,
                                    "reason": "x",
                                }
                            ]
                        ),
                        ["a"],
                    )

    def test_missing_candidate_is_a_parse_error(self):
        with self.assertRaises(ScoreParseError):
            parse_scores(
                '[{"id":"a","stars":7,"reason":"x"}]',
                ["a", "b"],
            )


class ScoringRetryTests(unittest.TestCase):
    def test_retry_once_then_succeed(self):
        agent = FakeAgent(
            ["not json", score_reply(("a", 9, "很合适"))]
        )
        scored = score_candidates([record("a")], agent)

        self.assertEqual(len(agent.calls), 2)
        self.assertEqual(agent.calls[0], agent.calls[1])
        self.assertEqual(scored[0].stars, 9)

    def test_missing_stars_triggers_retry_and_then_fails(self):
        bad = '[{"id":"a","reason":"没有星级"}]'
        agent = FakeAgent([bad, bad])

        with self.assertRaises(ScoreError):
            score_candidates([record("a")], agent)

        self.assertEqual(len(agent.calls), 2)

    def test_non_integer_stars_triggers_retry_and_then_fails(self):
        bad = '[{"id":"a","stars":7.5,"reason":"小数"}]'
        agent = FakeAgent([bad, bad])

        with self.assertRaises(ScoreError):
            score_candidates([record("a")], agent)

        self.assertEqual(len(agent.calls), 2)

    def test_all_candidates_are_scored_in_one_prompt(self):
        agent = FakeAgent(
            [score_reply(("a", 9, "很合适"), ("b", 8, "合适"))]
        )
        scored = score_candidates(
            [record("a"), record("b")],
            agent,
        )

        self.assertEqual(len(agent.calls), 1)
        self.assertEqual([item.stars for item in scored], [9, 8])
        self.assertIn("a | Aa |", agent.calls[0])
        self.assertIn("b | Ab |", agent.calls[0])

    def test_empty_candidates_never_call_the_agent(self):
        agent = FakeAgent([score_reply(("a", 9, "x"))])
        self.assertEqual(score_candidates([], agent), [])
        self.assertEqual(agent.calls, [])

    def test_prompt_contains_one_line_per_candidate(self):
        prompt = build_scoring_prompt(
            [
                record("a", "数据标注", project="A100"),
                record("b", "评测", project="A101"),
            ]
        )
        self.assertIn("id | 项目号 | 名称 | 时薪", prompt)
        self.assertIn("a | A100 | 数据标注 | 20-30/时 | 1 | PC", prompt)
        self.assertIn("b | A101 | 评测 | 20-30/时 | 1 | PC", prompt)


class CandidateFilterTests(unittest.TestCase):
    def test_description_is_not_used_for_the_email_prefilter(self):
        by_description = record(
            "desc",
            name="视觉设计",
            tags=("设计",),
            description="<p>需要数据标注经验</p>",
        )
        from jobwatch.recommend import select_added_candidates

        self.assertEqual(
            select_added_candidates([by_description], ["数据"], 25),
            [],
        )

    def test_title_and_tags_still_match(self):
        by_name = record("name", "Agent 数据项目")
        by_tag = record("tag", "普通招募", tags=("模型评测",))
        from jobwatch.recommend import select_added_candidates

        selected = select_added_candidates(
            [by_name, by_tag],
            ["agent", "模型"],
            25,
        )
        self.assertEqual(
            {item.id for item in selected},
            {"name", "tag"},
        )

    def test_min_stars_is_inclusive(self):
        scores = [
            ScoredCandidate(record("six"), 6, "六星"),
            ScoredCandidate(record("seven"), 7, "七星"),
        ]
        high = filter_high_stars(scores, 7)
        self.assertEqual([item.id for item in high], ["seven"])


class EmailTests(unittest.TestCase):
    def test_email_contains_all_fields_and_no_password(self):
        item = ScoredCandidate(
            record(
                "mail",
                "数据标注高薪项目",
                project="A123",
                rate_max=30.0,
                applications=42,
                devices=("PC", "iPad"),
                tags=("数据", "评测"),
            ),
            9,
            "数据标注经验完全匹配",
        )
        fake_password = "fake-SMTP-password-9x"
        message = build_email([item], run_at=RUN_AT)
        text = plain_body(message)
        html_part = message.get_body(preferencelist=("html",))
        self.assertIsNotNone(html_part)
        html_body = html_part.get_content()

        self.assertEqual(message["Subject"], "招聘监控 高星招募 1 条")
        for value in (message["Subject"], text, html_body):
            self.assertNotIn(fake_password, value)
        for expected in (
            "A123",
            "数据标注高薪项目",
            "20-30/时",
            "42",
            "9/10",
            "数据标注经验完全匹配",
            "PC、iPad",
            "数据、评测",
        ):
            self.assertIn(expected, text)
            self.assertIn(expected, html_body)

    def test_stdout_notifier_prints_plain_text(self):
        stream = io.StringIO()
        notifier = StdoutNotifier(stream)
        notifier.send(
            [ScoredCandidate(record("out"), 8, "可投")],
            RUN_AT,
        )

        output = stream.getvalue()
        self.assertIn("Subject: 招聘监控 高星招募 1 条", output)
        self.assertIn("项目号：Aout", output)
        self.assertIn("打分理由：可投", output)


class CredentialTests(unittest.TestCase):
    def test_jobwatch_env_credentials_are_used(self):
        credentials = load_credentials(
            env={
                "JOBWATCH_SMTP_USER": "new@example.com",
                "JOBWATCH_SMTP_PASS": "new-pass",
            }
        )
        self.assertEqual(credentials.user, "new@example.com")
        self.assertEqual(credentials.password, "new-pass")

    def test_partial_jobwatch_env_is_an_error(self):
        with self.assertRaises(MailError) as caught:
            load_credentials(env={"JOBWATCH_SMTP_USER": "only-user"})
        message = str(caught.exception)
        self.assertIn("JOBWATCH_SMTP_USER", message)
        self.assertIn("JOBWATCH_SMTP_PASS", message)

    def test_missing_credentials_explains_both_config_methods(self):
        with self.assertRaises(MailError) as caught:
            load_credentials(env={})
        message = str(caught.exception)
        self.assertIn("JOBWATCH_SMTP_USER", message)
        self.assertIn("JOBWATCH_SMTP_PASS", message)
        self.assertIn("notify.email.credentials_path", message)

    def test_email_notifier_uses_configured_toml_path(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.toml"
            path.write_text(
                '[imap]\nuser = "toml@example.com"\n'
                'password = "toml-password"\n',
                encoding="utf-8",
            )
            notifier = EmailNotifier(toml_path=path)
            credentials = notifier._credentials_loader()

        self.assertEqual(credentials.user, "toml@example.com")
        self.assertEqual(credentials.password, "toml-password")

    def test_env_has_priority(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.toml"
            path.write_text(
                '[imap]\nuser = "toml@example.com"\n'
                'password = "toml-password"\n',
                encoding="utf-8",
            )
            credentials = load_credentials(
                env={
                    "JOBWATCH_SMTP_USER": "env@example.com",
                    "JOBWATCH_SMTP_PASS": "env-password",
                },
                toml_path=path,
            )
        self.assertEqual(credentials.user, "env@example.com")
        self.assertEqual(credentials.password, "env-password")

    def test_toml_fallback_and_repr_is_redacted(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.toml"
            toml_password = "toml-password"
            path.write_text(
                '[imap]\nuser = "toml@example.com"\n'
                'password = "toml-password"\n',
                encoding="utf-8",
            )
            credentials = load_credentials(env={}, toml_path=path)

        self.assertEqual(credentials.user, "toml@example.com")
        self.assertEqual(credentials.password, toml_password)
        rendered = repr(credentials)
        self.assertNotIn("toml@example.com", rendered)
        self.assertNotIn(toml_password, rendered)

    def test_partial_env_is_an_error(self):
        with self.assertRaises(MailError):
            load_credentials(
                env={"JOBWATCH_SMTP_USER": "only-user"},
                toml_path=Path("does-not-exist.toml"),
            )

    def test_missing_file_is_an_error(self):
        with self.assertRaises(MailError) as caught:
            load_credentials(
                env={},
                toml_path=Path("does-not-exist.toml"),
            )
        self.assertIn("JOBWATCH_SMTP_USER", str(caught.exception))


class FakeSMTP:
    def __init__(self, *, login_error=None, send_error=None):
        self.login_error = login_error
        self.send_error = send_error
        self.login_calls = []
        self.send_calls = []
        self.quit_calls = 0
        self.close_calls = 0

    def login(self, user, password):
        self.login_calls.append((user, password))
        if self.login_error is not None:
            raise self.login_error

    def sendmail(self, sender, recipients, data):
        self.send_calls.append((sender, recipients, data))
        if self.send_error is not None:
            raise self.send_error
        return {}

    def quit(self):
        self.quit_calls += 1

    def close(self):
        self.close_calls += 1


class MailerTests(unittest.TestCase):
    def _message(self):
        return build_email(
            [ScoredCandidate(record("m"), 9, "匹配")],
            run_at=RUN_AT,
        )

    def test_connect_failure_retries_once(self):
        smtp = FakeSMTP()
        attempts = []
        sleeps = []

        def factory(host, port, *, timeout, context):
            attempts.append((host, port, timeout))
            if len(attempts) == 1:
                raise OSError("offline")
            return smtp

        mailer = GmailMailer(
            Credentials("me@example.com", "app-password"),
            smtp_factory=factory,
            sleep=sleeps.append,
        )
        mailer.send(self._message())

        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], ("smtp.gmail.com", 465, 30.0))
        self.assertEqual(sleeps, [2.0])
        self.assertEqual(len(smtp.send_calls), 1)

    def test_login_failure_retries_once_then_fails(self):
        smtp = FakeSMTP(login_error=OSError("bad login"))
        attempts = []

        def factory(host, port, *, timeout, context):
            attempts.append(host)
            return smtp

        mailer = GmailMailer(
            Credentials("me@example.com", "app-password"),
            smtp_factory=factory,
            sleep=lambda seconds: None,
        )
        with self.assertRaises(MailError):
            mailer.send(self._message())

        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(smtp.login_calls), 2)
        self.assertEqual(smtp.send_calls, [])

    def test_sendmail_failure_is_never_retried(self):
        smtp = FakeSMTP(send_error=OSError("send broke"))
        attempts = []

        def factory(host, port, *, timeout, context):
            attempts.append(host)
            return smtp

        mailer = GmailMailer(
            Credentials("me@example.com", "app-password"),
            smtp_factory=factory,
            sleep=lambda seconds: None,
        )
        with self.assertRaises(MailError):
            mailer.send(self._message())

        self.assertEqual(len(attempts), 1)
        self.assertEqual(len(smtp.send_calls), 1)

    def test_sender_and_recipient_are_the_same_account(self):
        smtp = FakeSMTP()

        def factory(host, port, *, timeout, context):
            return smtp

        message = self._message()
        mailer = GmailMailer(
            Credentials("me@example.com", "app-password"),
            smtp_factory=factory,
            sleep=lambda seconds: None,
        )
        mailer.send(message)

        self.assertEqual(message["From"], "me@example.com")
        self.assertEqual(message["To"], "me@example.com")
        sender, recipients, _ = smtp.send_calls[0]
        self.assertEqual(sender, "me@example.com")
        self.assertEqual(recipients, ["me@example.com"])

    def test_sent_payload_does_not_contain_the_password(self):
        password = "fake-SMTP-password-9f3"
        smtp = FakeSMTP()

        def factory(host, port, *, timeout, context):
            return smtp

        mailer = GmailMailer(
            Credentials("me@example.com", password),
            smtp_factory=factory,
            sleep=lambda seconds: None,
        )
        mailer.send(self._message())

        payload = smtp.send_calls[0][2].decode("utf-8", errors="replace")
        self.assertNotIn(password, payload)

    def test_sent_payload_uses_crlf_line_endings(self):
        smtp = FakeSMTP()

        def factory(host, port, *, timeout, context):
            return smtp

        mailer = GmailMailer(
            Credentials("me@example.com", "app-password"),
            smtp_factory=factory,
            sleep=lambda seconds: None,
        )
        mailer.send(self._message())

        payload = smtp.send_calls[0][2]
        self.assertIn(b"\r\n", payload)
        self.assertNotIn(b"\n", payload.replace(b"\r\n", b""))


class FakeProcess:
    def __init__(self, *, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class AlmaAgentTests(unittest.TestCase):
    def test_spawn_then_send_uses_and_persists_thread_id(self):
        calls = []
        reply = score_reply(("a", 9, "匹配"))

        def runner(argv, **kwargs):
            calls.append(argv)
            if "spawn" in argv:
                return FakeProcess(stdout="mx0fylag7b94afx06dc\n")
            if "wait" in argv:
                return FakeProcess(
                    stdout=(
                        "=== eliteai-scorer "
                        "[mx0fylag7b94afx06dc] — done\n"
                        f"{reply}\n\n"
                    )
                )
            return FakeProcess()

        with tempfile.TemporaryDirectory() as temp:
            state_path = Path(temp) / "state.json"
            agent = AlmaThreadAgent(
                state_path,
                command=["alma"],
                runner=runner,
            )
            first = agent("score this")
            second = agent("score this again")
            payload = json.loads(state_path.read_text(encoding="utf-8"))

        self.assertEqual(first, reply)
        self.assertEqual(second, reply)
        self.assertEqual(
            payload["scorer_thread_id"],
            "mx0fylag7b94afx06dc",
        )
        self.assertIn("spawn", calls[0])
        self.assertIn("wait", calls[1])
        self.assertIn("send", calls[2])
        self.assertIn("wait", calls[3])
        self.assertNotIn("spawn", calls[2])

    def test_alma_scorer_uses_same_persistent_thread(self):
        reply = score_reply(("a", 9, "匹配"))

        def runner(argv, **kwargs):
            if "spawn" in argv:
                return FakeProcess(stdout="mx0fylag7b94afx06dc\n")
            if "wait" in argv:
                return FakeProcess(
                    stdout=(
                        "=== eliteai-scorer "
                        "[mx0fylag7b94afx06dc] — done\n"
                        f"{reply}\n"
                    )
                )
            return FakeProcess()

        with tempfile.TemporaryDirectory() as temp:
            scorer = AlmaScorer(
                Path(temp) / "state.json",
                command=["alma"],
                runner=runner,
            )
            scores = scorer.score([record("a")])

        self.assertEqual(scores["a"].stars, 9)

    def test_extract_reply_removes_wait_header(self):
        reply = extract_reply(
            "=== eliteai-scorer [mx0abc] — done\n"
            '[{"id":"a","stars":7,"reason":"x"}]\n'
        )
        self.assertEqual(
            reply,
            '[{"id":"a","stars":7,"reason":"x"}]',
        )

    def test_parse_thread_id(self):
        self.assertEqual(
            parse_thread_id("mx0fylag7b94afx06dc\n"),
            "mx0fylag7b94afx06dc",
        )


class PipelineTests(unittest.TestCase):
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

    def _run(self, root, records, *, extra=(), agent=None, mailer=None):
        args = self._args(root, *extra)
        config = Config(
            keywords=("数据", "模型"),
            default_threshold=25,
            snapshot_retention=30,
            display_name="EliteAI",
        )
        output = io.StringIO()
        error = io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = run(
                args,
                config,
                fetcher=lambda: list(records),
                now=RUN_AT,
                agent=agent,
                mailer=mailer,
            )
        return code, output.getvalue(), error.getvalue()

    def test_empty_candidates_does_not_call_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([score_reply(("paused", 9, "x"))])
            sent = []
            code, _, _ = self._run(
                root,
                [record("paused", status="PAUSE")],
                agent=agent,
                mailer=sent.append,
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(agent.calls, [])
        self.assertEqual(sent, [])
        self.assertIn("candidates=0", log)
        self.assertIn("sent=no", log)

    def test_agent_failure_sends_nothing_and_exits_2(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([ScoreError("agent exploded")])
            sent = []
            code, _, error = self._run(
                root,
                [record("new")],
                agent=agent,
                mailer=sent.append,
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 2)
        self.assertEqual(sent, [])
        self.assertIn("scoring failed", error)
        self.assertIn("error=score:", log)

    def test_two_bad_replies_send_nothing_and_exit_2(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent(["not json", "still not json"])
            sent = []
            code, _, _ = self._run(
                root,
                [record("new")],
                agent=agent,
                mailer=sent.append,
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 2)
        self.assertEqual(len(agent.calls), 2)
        self.assertEqual(sent, [])
        self.assertIn("could not parse", log)

    def test_high_star_candidate_sends_one_email(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([score_reply(("high", 9, "非常匹配"))])
            sent = []
            code, _, _ = self._run(
                root,
                [record("high")],
                agent=agent,
                mailer=sent.append,
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(
            sent[0]["Subject"],
            "EliteAI 高星招募 1 条",
        )
        self.assertIn("Ahigh", plain_body(sent[0]))
        self.assertIn("scores=high:9", log)
        self.assertIn("sent=yes", log)

    def test_below_min_stars_sends_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([score_reply(("low", 6, "一般"))])
            sent = []
            code, _, error = self._run(
                root,
                [record("low")],
                agent=agent,
                mailer=sent.append,
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(sent, [])
        self.assertIn("--min-stars 7", error)
        self.assertIn("scores=low:6", log)
        self.assertIn("sent=no", log)

    def test_mail_failure_logs_and_exits_3(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([score_reply(("high", 9, "匹配"))])

            def fail(message):
                raise MailError("smtp down")

            code, _, error = self._run(
                root,
                [record("high")],
                agent=agent,
                mailer=fail,
            )
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 3)
        self.assertIn("email failed", error)
        self.assertIn("error=mail:", log)
        self.assertIn("sent=no", log)

    def test_dry_run_prints_email_but_does_not_send(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([score_reply(("dry", 8, "可以投"))])
            sent = []
            code, output, _ = self._run(
                root,
                [record("dry")],
                extra=("--dry-run",),
                agent=agent,
                mailer=sent.append,
            )
            report_exists = (root / "report.html").exists()
            snapshots_exist = (root / "snapshots").exists()
            changes_exist = (root / "changes").exists()
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(sent, [])
        self.assertIn("Subject: EliteAI 高星招募 1 条", output)
        self.assertIn("项目号：Adry", output)
        self.assertIn("[dry-run] email not sent", output)
        self.assertFalse(report_exists)
        self.assertFalse(snapshots_exist)
        self.assertFalse(changes_exist)
        self.assertIn("sent=no", log)

    def test_no_score_skips_agent_and_email(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = FakeAgent([score_reply(("new", 9, "x"))])
            sent = []
            code, _, _ = self._run(
                root,
                [record("new")],
                extra=("--no-score",),
                agent=agent,
                mailer=sent.append,
            )
            report_exists = (root / "report.html").exists()
            log = (root / "run.log").read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertEqual(agent.calls, [])
        self.assertEqual(sent, [])
        self.assertTrue(report_exists)
        self.assertIn("candidates=1", log)
        self.assertIn("sent=no", log)


if __name__ == "__main__":
    unittest.main()
