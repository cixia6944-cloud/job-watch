from __future__ import annotations

import unittest

from jobwatch.changes import StatusChange, build_changes
from jobwatch.cli import render_summary
from jobwatch.recommend import plain_text, select_recommendations
from jobwatch.report import render_report
from tests.support import RUN_AT, change, job


class ChangeTests(unittest.TestCase):
    def test_added_gone_and_status_change(self):
        previous = [
            job("keep", "Keep", status="PAUSE"),
            job("gone", "Gone"),
            job("same", "Same"),
        ]
        current = [
            job("keep", "Keep renamed", status="RUNNING"),
            job("same", "Same"),
            job("new", "New"),
        ]
        result = build_changes(previous, current, RUN_AT)

        self.assertEqual(
            [item.id for item in result.added], ["new"]
        )
        self.assertEqual(
            [item.id for item in result.gone], ["gone"]
        )
        self.assertEqual(result.status_changed[0].id, "keep")
        self.assertEqual(result.status_changed[0].from_status, "PAUSE")
        self.assertEqual(result.status_changed[0].to_status, "RUNNING")
        self.assertEqual(result.total, 3)
        payload = result.as_dict()
        self.assertEqual(payload["runAt"], "2026-11-28T14:00:00Z")
        self.assertEqual(payload["added"][0]["id"], "new")
        self.assertEqual(
            payload["statusChanged"],
            [{
                "id": "keep",
                "name": "Keep renamed",
                "from": "PAUSE",
                "to": "RUNNING",
            }],
        )


class RecommendationTests(unittest.TestCase):
    def test_threshold_is_inclusive(self):
        included = job("high", "数据标注", rate_max=25.0)
        excluded = job("low", "Python 数据标注", rate_max=24.99)
        result = select_recommendations(
            [included, excluded],
            change(added=(included, excluded)),
            ["数据"],
            25,
        )

        self.assertEqual([item.id for item in result], ["high"])

    def test_keywords_cover_name_tags_and_stripped_html(self):
        by_name = job("name", "Agent 数据项目")
        by_tag = job("tag", "普通招募", tags=("模型评测",))
        by_html = job(
            "html",
            "普通招募",
            description="<p>面向 <strong>Agent</strong> 的语料清洗</p>",
        )
        miss = job("miss", "视觉设计", description="<p>绘制插画</p>")
        jobs = [by_name, by_tag, by_html, miss]

        selected = select_recommendations(
            jobs,
            change(added=tuple(jobs)),
            ["agent", "模型", "清洗"],
            25,
        )

        self.assertEqual(
            {item.id for item in selected},
            {"name", "tag", "html"},
        )
        self.assertEqual(
            plain_text("<p>Agent &amp; 语料</p>"), " Agent & 语料 "
        )

    def test_app_only_is_excluded_but_pc_is_included(self):
        pc = job("pc", "数据标注", devices=("iPad", "PC"))
        app = job("app", "数据标注", devices=("APP",))
        jobs = [pc, app]

        selected = select_recommendations(
            jobs,
            change(added=tuple(jobs)),
            ["数据"],
            25,
        )

        self.assertEqual([item.id for item in selected], ["pc"])

    def test_promoted_running_record_is_recommended(self):
        promoted = job(
            "promoted", "后端数据平台", status="RUNNING", rate_max=80
        )
        paused = job("paused", "数据项目", status="PAUSE", rate_max=80)
        result = select_recommendations(
            [promoted, paused],
            change(
                status_changed=(
                    StatusChange(
                        "promoted",
                        "后端数据平台",
                        "PAUSE",
                        "RUNNING",
                    ),
                )
            ),
            ["数据"],
            25,
        )

        self.assertEqual([item.id for item in result], ["promoted"])

    def test_low_competition_sorts_before_high_pay_popular_item(self):
        quiet = job("quiet", "数据标注", rate_max=25, applications=2)
        crowded = job("crowded", "数据标注", rate_max=80, applications=900)
        jobs = [crowded, quiet]

        selected = select_recommendations(
            jobs,
            change(added=tuple(jobs)),
            ["数据"],
            25,
        )

        self.assertEqual(
            [item.id for item in selected],
            ["quiet", "crowded"],
        )


class SummaryAndReportTests(unittest.TestCase):
    def test_no_changes_summary_is_exact(self):
        result = change(total=224)
        self.assertEqual(
            render_summary(result, []),
            "SUMMARY added=0 gone=0 status=0 matched=0 total=224",
        )

    def test_summary_has_one_record_per_line(self):
        promoted = job("promoted", "后端数据平台", rate_max=80)
        gone = job("old", "旧数据项目", rate_max=40)
        result = change(
            added=(promoted,),
            gone=(gone,),
            status_changed=(
                StatusChange(
                    "promoted",
                    "后端数据平台",
                    "PAUSE",
                    "RUNNING",
                ),
            ),
            total=224,
        )
        summary = render_summary(result, [promoted])
        lines = summary.splitlines()

        self.assertEqual(
            lines[0],
            "SUMMARY added=1 gone=1 status=1 matched=1 total=224",
        )
        self.assertEqual(
            lines[1],
            "MATCH Apromoted 后端数据平台 20-80/时 申请1 TEXT 数据标注",
        )
        self.assertEqual(
            lines[2],
            "NEW Apromoted 后端数据平台 20-80/时 申请1 TEXT 数据标注",
        )
        self.assertEqual(
            lines[3],
            "GONE Aold 旧数据项目 20-40/时 申请1 TEXT 数据标注",
        )
        self.assertEqual(len(lines), 4)

    def test_report_is_self_contained_and_added_list_is_closed(self):
        added = job(
            "new",
            "Agent 数据清洗",
            rate_max=50,
            applications=3,
        )
        result = change(added=(added,), total=1)
        report = render_report(RUN_AT, result, [added])

        self.assertIn("<!doctype html>", report)
        self.assertIn("全部新增", report)
        self.assertIn("<details>", report)
        self.assertNotIn("<details open", report)
        self.assertNotIn("http://", report)
        self.assertNotIn("https://", report)
        self.assertNotIn("<script", report)

    def test_report_uses_configured_display_name(self):
        report = render_report(
            RUN_AT,
            change(total=0),
            [],
            display_name="测试站",
        )

        self.assertIn("<title>测试站 招募变更</title>", report)
        self.assertIn('<div class="eyebrow">测试站 Watch</div>', report)


if __name__ == "__main__":
    unittest.main()
