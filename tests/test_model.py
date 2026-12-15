from __future__ import annotations

import json
import unittest

from jobwatch.model import (
    Job,
    list_text,
    rate_text,
    record_for_json,
)


class ModelTests(unittest.TestCase):
    def test_rate_text_variants(self):
        self.assertEqual(
            rate_text(Job("a", "A", rate_min=20, rate_max=30)),
            "20-30/时",
        )
        self.assertEqual(
            rate_text(Job("b", "B", rate_max=30)),
            "≤30/时",
        )
        self.assertEqual(
            rate_text(Job("c", "C", rate_min=20)),
            "≥20/时",
        )
        self.assertEqual(rate_text(Job("d", "D")), "—")

    def test_list_text_accepts_tuples_strings_and_empty(self):
        self.assertEqual(list_text(("PC", "iPad"), "、"), "PC、iPad")
        self.assertEqual(list_text("数据"), "数据")
        self.assertEqual(list_text(()), "—")

    def test_raw_record_is_preserved_for_snapshot_replay(self):
        raw = {"recruitmentId": "one", "recruitmentName": "A"}
        job = Job("one", "A", raw=raw)

        self.assertEqual(record_for_json(job), raw)
        self.assertIsNot(record_for_json(job), raw)

    def test_normalized_fallback_is_json_serializable(self):
        job = Job(
            "one",
            "A",
            status="RUNNING",
            rate_min=20,
            rate_max=30,
            devices=("PC",),
            tags=("数据",),
        )

        payload = record_for_json(job)
        self.assertEqual(payload["id"], "one")
        self.assertEqual(payload["devices"], ["PC"])
        json.dumps(payload, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
