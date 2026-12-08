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

    def test_transient_retry_preserves_attempts_and_answer(self):
        class Client:
            count = 0

            async def parse_with_telemetry(self, **kwargs):
                self.count += 1
                if self.count == 1:
                    raise RuntimeError("temporary fake error")
                return SimpleNamespace(
                    parsed=SimpleNamespace(answer="fictional answer"),
                    usage={},
                    usage_observed=False,
                    latency_ms=1,
                )

        def retry(exc, attempt, remaining):
            return {"retry_allowed": True, "retry_delay": 0}

        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            client = Client()
            self.assertTrue(
                asyncio.run(
                    lab.run_jobs(
                        jobs, client, None, out, spacing=0, retry_decider=retry
                    )
                )
            )
            events = lab.read_events(out)
            self.assertEqual(client.count, 4)
            self.assertEqual([e["attempt"] for e in events[:4]], [1, 1, 2, 2])
            result = lab.summarize({"jobs": jobs}, events, [], self.rubric)
            self.assertEqual(result["attempt_count"], 4)
            self.assertEqual(result["failed_attempt_count"], 1)
            self.assertEqual(result["counts"]["oracle"], {"review": 3})

    def test_resume_does_not_repeat_answer_and_caps_new_calls(self):
        class Client:
            count = 0

            async def parse_with_telemetry(self, **kwargs):
                self.count += 1
                return SimpleNamespace(
                    parsed=SimpleNamespace(answer="new answer"),
                    usage={},
                    usage_observed=False,
                    latency_ms=1,
                )

        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        first = {
            "id": jobs[0]["id"],
            "input_sha256": jobs[0]["input_sha256"],
            "attempt": 1,
        }
        second = {
            "id": jobs[1]["id"],
            "input_sha256": jobs[1]["input_sha256"],
            "attempt": 1,
        }
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            log = out / "events.jsonl"
            for row in (
                {**first, "status": "started"},
                {
                    **first,
                    "status": "answered",
                    "answer": "old answer",
                    "answer_sha256": lab.digest("old answer"),
                },
                {**second, "status": "started"},
                {
                    **second,
                    "status": "provider_or_output_error",
                    "error_type": "InternalServerError",
                },
            ):
                lab.append_event(log, row)
            client = Client()
            self.assertFalse(
                asyncio.run(
                    lab.run_jobs(jobs, client, None, out, spacing=0, max_calls=1)
                )
            )
            events = lab.read_events(out)
            self.assertEqual(client.count, 1)
            self.assertEqual(events[1]["answer"], "old answer")
            self.assertEqual(events[-1]["attempt"], 2)
            result = lab.summarize({"jobs": jobs}, events, [], self.rubric)
            self.assertEqual(result["counts"]["oracle"], {"review": 2, "untested": 1})

    def test_retry_stops_at_attempt_limit(self):
        class Client:
            count = 0

            async def parse_with_telemetry(self, **kwargs):
                self.count += 1
                raise RuntimeError("temporary fake error")

        def retry(exc, attempt, remaining):
            return {"retry_allowed": True, "retry_delay": 0}

        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            client = Client()
            self.assertFalse(
                asyncio.run(
                    lab.run_jobs(
                        jobs, client, None, out, spacing=0, retry_decider=retry
                    )
                )
            )
            self.assertEqual(client.count, 3)
            result = lab.summarize(
                {"jobs": jobs}, lab.read_events(out), [], self.rubric
            )
            self.assertEqual(result["attempt_count"], 3)
            self.assertEqual(result["failed_attempt_count"], 3)
            self.assertEqual(
                result["counts"]["oracle"],
                {"provider_or_output_error": 1, "untested": 2},
            )

    def test_attempt_after_answer_rejected(self):
        jobs = lab.schedule(self.manifest, ("D25",), "en", ("oracle",))
        row = {"id": jobs[0]["id"], "input_sha256": jobs[0]["input_sha256"]}
        with self.assertRaises(ValueError):
            lab.attempt_events(
                jobs,
                [
                    {**row, "status": "started", "attempt": 1},
                    {
                        **row,
                        "status": "answered",
                        "attempt": 1,
                        "answer": "first",
                        "answer_sha256": lab.digest("first"),
                    },
                    {**row, "status": "started", "attempt": 2},
                ],
            )

    def test_resume_refuses_changed_prior_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in lab.LEGACY_RUN:
                (root / name).write_text("changed", encoding="utf-8")
            with self.assertRaises(ValueError):
                lab.admit_resume(root, self.manifest, self.rubric)

    def test_existing_provider_retry_policy(self):
        class SyntheticError(Exception):
            def __init__(self, code, retryable=None):
                super().__init__("synthetic failure")
                self.status_code = code
                self.retryable = retryable

        for code in (500, 502, 503):
            with self.subTest(code=code):
                result = lab.retry_details(SyntheticError(code), 1, 90)
                self.assertTrue(result["retry_allowed"])
                self.assertEqual(result["http_status"], code)
                self.assertGreaterEqual(result["retry_delay"], lab.SPACING)
        for code in (400, 401, 403, 429, 504):
            with self.subTest(code=code):
                result = lab.retry_details(SyntheticError(code), 1, 90)
                self.assertFalse(result["retry_allowed"])
        self.assertFalse(
            lab.retry_details(SyntheticError(500, False), 1, 90)["retry_allowed"]
        )
        self.assertFalse(lab.retry_details(SyntheticError(500), 3, 90)["retry_allowed"])
        self.assertFalse(lab.retry_details(SyntheticError(500), 1, 5)["retry_allowed"])
        self.assertFalse(
            lab.retry_details(RuntimeError("unknown"), 1, 90)["retry_allowed"]
        )

    def test_coverage_probe_matches_original_inputs(self):
        selected, variants, prompt, jobs, cap = lab.experiment_spec(
            self.manifest, "coverage-v2"
        )
        original = lab.schedule(self.manifest, selected, "en", variants)
        self.assertEqual(jobs, [job for job in original if job["trial"] == 1])
        self.assertEqual(len(jobs), 6)
        self.assertEqual(cap, 9)
        self.assertNotEqual(prompt, lab.PROMPT)
        self.assertIn("state the released count and known total explicitly", prompt)

    def test_decision_probe_keeps_original_prompt(self):
        selected, variants, prompt, jobs, cap = lab.experiment_spec(
            self.manifest, "decision-oracle"
        )
        self.assertEqual(selected, ("D28", "D30"))
        self.assertEqual(variants, ("oracle",))
        self.assertEqual(prompt, lab.PROMPT)
        self.assertEqual(len(jobs), 9)
        self.assertEqual(cap, 12)

    def test_experiment_plan_refuses_prompt_substitution(self):
        selected, variants, prompt, jobs, cap = lab.experiment_spec(
            self.manifest, "coverage-v2"
        )
        plan = {
            "experiment": "coverage-v2",
            "model": lab.MODEL,
            "selected": selected,
            "variants": variants,
            "language": "en",
            "max_new_calls": cap,
            "manifest_sha256": lab.digest(self.manifest),
            "rubric_sha256": lab.digest(self.rubric),
            "prompt_sha256": lab.digest(prompt),
            "system_prompt": prompt,
            "jobs": jobs,
        }
        lab.verify_plan(plan, self.manifest, self.rubric)
        plan["system_prompt"] = lab.PROMPT
        plan["prompt_sha256"] = lab.digest(lab.PROMPT)
        with self.assertRaises(ValueError):
            lab.verify_plan(plan, self.manifest, self.rubric)

    def test_session_boundary_preserves_matched_inputs(self):
        selected, variants, prompt, jobs, cap = lab.experiment_spec(
            self.manifest, "session-boundary"
        )
        original = lab.schedule(self.manifest, selected, "en", variants)
        expected = sorted(
            (job for job in original if job["step"] in lab.SESSION_STEPS),
            key=lambda job: (job["trial"], lab.SESSION_STEPS.index(job["step"])),
        )
        self.assertEqual(jobs, expected)
        self.assertEqual(len(jobs), 15)
        self.assertEqual(cap, 18)
        self.assertNotEqual(prompt, lab.PROMPT)
        self.assertEqual(jobs[0]["step"], "D30")
        self.assertEqual(jobs[1]["step"], "D6-A2-confirm")
        self.assertEqual(
            jobs[0]["payload"]["latest_owner_utterance"],
            jobs[1]["payload"]["latest_owner_utterance"],
        )
        self.assertEqual(jobs[0]["payload"]["context"]["open_questions"], [])
        self.assertEqual(
            jobs[1]["payload"]["context"]["open_questions"][0]["delivery"],
            "delivered",
        )


if __name__ == "__main__":
    unittest.main()
