"""Offline verification of the semantic diagnostic's separation and grading."""

import unittest

import lab
import semantic_probe as probe
from response_boundary import plan_response


class SemanticProbeTests(unittest.TestCase):
    def test_fixed_panel_has_all_languages_and_no_rubric_leak(self):
        jobs, private = probe.build_panel()
        self.assertEqual(len(jobs), 24)
        self.assertEqual(len(private), 24)
        self.assertEqual({job["language"] for job in jobs}, set(lab.LANGUAGES))
        for job in jobs:
            payload = job["payload"]
            self.assertEqual(job["input_sha256"], lab.digest(payload))
            self.assertEqual(
                set(payload),
                {
                    "latest_owner_utterance",
                    "recent_turns",
                    "delivered_alternatives",
                    "fresh_alternatives",
                },
            )
            self.assertFalse(lab.has_evaluation_key(payload))

    def test_same_utterance_has_different_lifecycle(self):
        jobs, _ = probe.build_panel()
        payloads = {job["id"]: job["payload"] for job in jobs}
        for language in lab.LANGUAGES:
            active = payloads[f"active:{language}"]
            stale = payloads[f"stale:{language}"]
            self.assertEqual(
                active["latest_owner_utterance"], stale["latest_owner_utterance"]
            )
            self.assertTrue(active["delivered_alternatives"])
            self.assertEqual(stale["delivered_alternatives"], [])

    def test_correct_semantic_proposals_route_as_expected(self):
        _, private = probe.build_panel()
        for key, (snapshot, intent, action) in private.items():
            with self.subTest(key=key):
                proposal = probe.assessment(snapshot, intent)
                result = plan_response(snapshot, proposal, current=snapshot.binding)
                self.assertEqual(result.action, action)

    def test_classifier_cannot_pick_a_question_among_multiple(self):
        _, private = probe.build_panel()
        for case in ("stale", "multiple"):
            snapshot, _, _ = private[f"{case}:en"]
            proposal = probe.assessment(snapshot, "confirm_alternatives")
            self.assertIsNone(proposal.question_id)
            self.assertEqual(
                plan_response(snapshot, proposal, current=snapshot.binding).action,
                "clarify",
            )

    def test_grading_retains_incorrect_and_missing_results(self):
        plan = probe.specification()
        job = plan["jobs"][0]
        row = {"id": job["id"], "input_sha256": job["input_sha256"]}
        label = "ordinary"
        events = [
            {**row, "status": "started"},
            {
                **row,
                "status": "answered",
                "answer": label,
                "answer_sha256": lab.digest(label),
            },
        ]
        result = probe.grade(plan, events)
        self.assertEqual(result["answered"], 1)
        self.assertEqual(result["intent_pass"], 0)
        self.assertEqual(result["route_pass"], 0)
        self.assertEqual(result["results"][1]["status"], "untested")
        events[1]["answer"] = "unresolved_reference"
        with self.assertRaises(ValueError):
            probe.grade(plan, events)

    def test_changed_plan_refused(self):
        plan = probe.specification()
        plan["system_prompt"] = "changed"
        with self.assertRaises(ValueError):
            probe.grade(plan, [])


if __name__ == "__main__":
    unittest.main()
