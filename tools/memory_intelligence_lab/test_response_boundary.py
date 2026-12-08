"""Offline contract checks with synthetic runtime-owned bindings."""

import unittest
from dataclasses import replace
from types import SimpleNamespace

from response_boundary import (
    Assessment,
    LifecycleSnapshot,
    QuestionView,
    TurnBinding,
    plan_response,
    render_english,
    snapshot_from_board,
)


class ResponseBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.turn = TurnBinding("runtime", "current", "t2", "digest", 1)
        self.note = QuestionView(
            "q1", "current", "t1", "confirm_alternatives", "the trip", ("A", "B")
        )
        self.snapshot = LifecycleSnapshot(self.turn, ("q1",), (), (self.note,))

    def route(self, intent, question_id=None, *, snapshot=None, binding=None):
        return plan_response(
            snapshot or self.snapshot,
            Assessment(binding or self.turn, intent, question_id),
            current=self.turn,
        )

    def render(self, plan):
        return render_english(plan, current=self.turn)

    def test_confirm_only_active_question(self):
        result = self.route("confirm_alternatives", "q1")
        self.assertEqual(result.action, "acknowledge_undecided")
        self.assertEqual(
            self.render(result), "Understood. You're still deciding between A and B."
        )
        self.assertNotIn("?", self.render(result))
        self.assertNotIn("saved", self.render(result))

    def test_no_eligible_antecedent_excludes_historical_options(self):
        inactive = replace(self.snapshot, answerable_ids=())
        for intent in ("confirm_alternatives", "unresolved_reference"):
            with self.subTest(intent=intent):
                result = self.route(intent, "q1", snapshot=inactive)
                self.assertEqual(result.action, "clarify")
                self.assertIsNone(result.question)
                self.assertEqual(
                    self.render(result),
                    "Which options or topic are you referring to?",
                )

    def test_cross_session_note_rejected_even_if_id_matches(self):
        stale = replace(self.note, session_id="previous")
        result = self.route(
            "confirm_alternatives",
            "q1",
            snapshot=replace(self.snapshot, questions=(stale,)),
        )
        self.assertEqual(result.action, "clarify")

    def test_model_cannot_select_between_multiple_questions(self):
        other = replace(self.note, question_id="q2")
        snapshot = replace(
            self.snapshot, answerable_ids=("q1", "q2"), questions=(self.note, other)
        )
        self.assertEqual(
            self.route("confirm_alternatives", "q1", snapshot=snapshot).action,
            "clarify",
        )

    def test_unknown_or_missing_question_id_rejected(self):
        for question_id in (None, "wrong"):
            with self.subTest(question_id=question_id):
                self.assertEqual(
                    self.route("confirm_alternatives", question_id).action, "clarify"
                )

    def test_stale_request_and_revision_blocked(self):
        for binding in (
            replace(self.turn, revision=0),
            replace(self.turn, turn_id="t1"),
            replace(self.turn, source_digest="different"),
            replace(self.turn, runtime_id="old-runtime"),
        ):
            with self.subTest(binding=binding):
                self.assertEqual(
                    self.route("confirm_alternatives", "q1", binding=binding).action,
                    "blocked",
                )
                snapshot = replace(self.snapshot, binding=binding)
                self.assertEqual(
                    self.route("confirm_alternatives", "q1", snapshot=snapshot).action,
                    "blocked",
                )

    def test_only_new_current_offer_can_ask(self):
        note = replace(self.note, origin_turn_id="t2")
        snapshot = LifecycleSnapshot(self.turn, (), ("q1",), (note,))
        result = self.route("fresh_alternatives", "q1", snapshot=snapshot)
        self.assertEqual(result.action, "ask_once")
        self.assertEqual(self.render(result).count("?"), 1)
        self.assertEqual(
            self.route(
                "fresh_alternatives", "q1", snapshot=replace(snapshot, offered_ids=())
            ).action,
            "clarify",
        )
        self.assertEqual(self.route("fresh_alternatives", "q1").action, "clarify")

    def test_explicit_choice_and_historical_request_delegated(self):
        for intent in ("explicit_choice", "explicit_request", "ordinary"):
            with self.subTest(intent=intent):
                result = self.route(intent)
                self.assertEqual(result.action, "delegate")
                self.assertIsNone(self.render(result))
                self.assertEqual(self.route(intent, "q1").action, "blocked")

    def test_dismissal_requires_eligible_antecedent(self):
        result = self.route("dismiss_alternatives", "q1")
        self.assertEqual(result.action, "acknowledge_dismissal")
        inactive = replace(self.snapshot, answerable_ids=())
        self.assertEqual(
            self.route("dismiss_alternatives", "q1", snapshot=inactive).action,
            "clarify",
        )

    def test_invalid_or_duplicate_question_data_fails_closed(self):
        for note in (
            replace(self.note, kind="unclear"),
            replace(self.note, options=("A",)),
            replace(self.note, options=("A", "a")),
            replace(self.note, origin_turn_id="t2"),
        ):
            with self.subTest(note=note):
                snapshot = replace(self.snapshot, questions=(note,))
                self.assertEqual(
                    self.route("confirm_alternatives", "q1", snapshot=snapshot).action,
                    "clarify",
                )
        duplicate = replace(self.snapshot, questions=(self.note, self.note))
        self.assertEqual(
            self.route("confirm_alternatives", "q1", snapshot=duplicate).action,
            "clarify",
        )
        self.assertEqual(self.route("made_up_intent").action, "blocked")

    def test_late_render_rejects_stale_plan(self):
        plan = self.route("confirm_alternatives", "q1")
        self.assertIsNone(render_english(plan, current=replace(self.turn, revision=2)))

    def test_board_adapter_preserves_admission_receipt_and_identity(self):
        note = SimpleNamespace(
            question_id="q1",
            session_id="current",
            turn_id="t1",
            kind="confirm_alternatives",
            subject="the trip",
            details=("destination",),
            choices=(("destination", ("A", "B")),),
        )
        source = SimpleNamespace(
            runtime_id="runtime",
            session_id="current",
            turn_id="t2",
            digest="digest",
            clarification_ids=("q1",),
            turns=(SimpleNamespace(turn_id="t1"), SimpleNamespace(turn_id="t2")),
        )
        board = SimpleNamespace(
            pending=lambda session: [note], by_id=lambda session, key: note
        )
        snapshot = snapshot_from_board(self.turn, source, board)
        self.assertEqual(snapshot, self.snapshot)
        source.clarification_ids = ()
        snapshot = snapshot_from_board(self.turn, source, board)
        self.assertEqual(
            self.route("confirm_alternatives", "q1", snapshot=snapshot).action,
            "clarify",
        )
        source.turns = (SimpleNamespace(turn_id="t2"),)
        source.clarification_ids = ("q1",)
        expired = snapshot_from_board(self.turn, source, board)
        self.assertEqual(expired.questions, ())
        self.assertEqual(
            self.route("confirm_alternatives", "q1", snapshot=expired).action,
            "clarify",
        )
        source.clarification_ids = ()
        note.turn_id = "t2"
        offered = snapshot_from_board(self.turn, source, board, offered=(note,))
        self.assertEqual(offered.offered_ids, ("q1",))
        impostor = SimpleNamespace(**vars(note))
        rejected = snapshot_from_board(self.turn, source, board, offered=(impostor,))
        self.assertEqual(rejected.offered_ids, ())
        del source.clarification_ids
        with self.assertRaises(ValueError):
            snapshot_from_board(self.turn, source, board)


if __name__ == "__main__":
    unittest.main()
