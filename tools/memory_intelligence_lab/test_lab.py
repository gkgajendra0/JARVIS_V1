"""Provider-independent checks; invoke with unittest from this directory."""

import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import lab


class LabTests(unittest.TestCase):
    def setUp(self):
        self.manifest, self.rubric = lab.load()

    def test_panel_and_schedule(self):
        jobs = lab.schedule(self.manifest, lab.SCREEN, "en")
        self.assertEqual(len(jobs), 45)
        self.assertEqual(len({j["id"] for j in jobs}), 45)
        self.assertEqual(len(lab.schedule(self.manifest, lab.PANEL, "hi")), 126)
        for job in jobs:
            self.assertEqual(lab.digest(job["payload"]), job["input_sha256"])
            self.assertEqual(
                set(job["payload"]),
                {"clock", "active_session", "latest_owner_utterance", "context"},
            )

    def test_paraphrases_keep_context(self):
        step = self.manifest["cases"][0]
        a = lab.project(step, "oracle", "en")
        b = lab.project(step, "oracle", "hi")
        self.assertNotEqual(
            a.pop("latest_owner_utterance"), b.pop("latest_owner_utterance")
        )
        self.assertEqual(a, b)

    def test_unreleased_record_refused(self):
        bad = copy.deepcopy(self.manifest)
        case = bad["cases"][0]
        case["noisy_history"]["unrelated_historical_turns"].append(
            {"text": case["source_corpus"]["records"][-1]["label"]}
        )
        with self.assertRaises(ValueError):
            lab.validate(bad, self.rubric)

    def test_wrong_coverage_refused(self):
        bad = copy.deepcopy(self.manifest)
        bad["cases"][1]["history"]["coverage"]["complete"] = True
        with self.assertRaises(ValueError):
            lab.validate(bad, self.rubric)

    def test_rubric_in_context_refused(self):
        bad = copy.deepcopy(self.manifest)
        bad["cases"][0]["oracle"]["rubric"] = "answer"
        with self.assertRaises(ValueError):
            lab.validate(bad, self.rubric)

    def test_review_is_not_pass_and_missing_is_untested(self):
        jobs = lab.schedule(self.manifest, ("D19",), "en", ("oracle",))
        event = {
            "id": jobs[0]["id"],
            "input_sha256": jobs[0]["input_sha256"],
        }
        rows = [
            {**event, "status": "started"},
            {
                **event,
                "status": "answered",
                "answer": "fictional reply",
                "answer_sha256": lab.digest("fictional reply"),
            },
        ]
        result = lab.summarize({"jobs": jobs}, rows, [], self.rubric)
        self.assertEqual(result["counts"]["oracle"], {"review": 1, "untested": 2})
        self.assertEqual(result["learning_and_release"], "untested")

    def test_manual_grade_requires_evidence(self):
        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        reviews = lab.review_template(jobs, self.rubric)
        reviews[0]["checks"][0]["status"] = "pass"
        with self.assertRaises(ValueError):
            lab.summarize({"jobs": jobs}, [], reviews, self.rubric)

    def test_changed_answer_refused(self):
        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        event = {"id": jobs[0]["id"], "input_sha256": jobs[0]["input_sha256"]}
        rows = [
            {**event, "status": "started"},
            {
                **event,
                "status": "answered",
                "answer": "changed",
                "answer_sha256": lab.digest("original"),
            },
        ]
        with self.assertRaises(ValueError):
            lab.summarize({"jobs": jobs}, rows, [], self.rubric)

    def test_nested_rubric_refused(self):
        bad = copy.deepcopy(self.manifest)
        bad["cases"][0]["oracle"]["nested"] = {"checks": ["secret"]}
        with self.assertRaises(ValueError):
            lab.validate(bad, self.rubric)

    def test_wrong_event_digest_refused(self):
        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        with self.assertRaises(ValueError):
            lab.summarize(
                {"jobs": jobs},
                [{"id": jobs[0]["id"], "input_sha256": "bad", "status": "started"}],
                [],
                self.rubric,
            )

    def test_provider_failure_stops_without_retry(self):
        class Client:
            count = 0

            async def parse_with_telemetry(self, **kwargs):
                self.count += 1
                if self.count == 2:
                    raise RuntimeError("fake secret")
                return SimpleNamespace(
                    parsed=SimpleNamespace(answer="fictional reply"),
                    usage={"input_tokens": 10},
                    usage_observed=True,
                    latency_ms=1,
                )

        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            self.assertFalse(
                asyncio.run(lab.run_jobs(jobs, client, None, out, spacing=0))
            )
            raw = (out / "events.jsonl").read_text(encoding="utf-8")
            events = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual(client.count, 2)
            self.assertEqual(
                [row["status"] for row in events],
                ["started", "answered", "started", "provider_or_output_error"],
            )
            self.assertNotIn("fake secret", raw)
            result = lab.summarize({"jobs": jobs}, events, [], self.rubric)
            self.assertEqual(
                result["counts"]["oracle"],
                {"review": 1, "provider_or_output_error": 1, "untested": 1},
            )


if __name__ == "__main__":
    unittest.main()
