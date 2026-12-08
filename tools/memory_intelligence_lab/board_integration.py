"""Real preserved coordinator board/admission tests; no inference or storage.

Run explicitly against f85fdf88's src in a separate clean worktree.
The regular R4 lab suite does not discover this file.
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import Mock

from response_boundary import (
    Assessment,
    TurnBinding,
    plan_response,
    render_english,
    snapshot_for_turn,
)

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.memory.learning_clarification import ALTERNATIVES, LearningClarification
from jarvis.memory.learning_runtime import PersonalLearningRuntime


class BoardIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.conversation = ConversationSession()
        self.conversation.start()
        authority = Mock()
        authority.runtime_id_for.return_value = "lab-runtime"
        self.runtime = PersonalLearningRuntime(
            authority, Mock(), Mock(spec=[]), Mock(spec=[]), Mock(spec=[])
        )
        # Capture actual observe_turn admission. No queue, policy, provider,
        # database or speaker authorization is exercised by this probe.
        self.runtime._route = Mock()
        self.board = self.runtime.clarifications
        self.origin = self.user("We could take the train or bus.")
        self.note = self.offer(self.origin)
        self.assertIs(
            self.board.by_id(self.conversation.session_id, self.note.question_id),
            self.note,
        )

    def user(self, text):
        self.conversation.begin_user_activity()
        return self.conversation.accept_turn(ConversationRole.USER, text)

    def offer(self, origin):
        note = LearningClarification(
            self.conversation.session_id,
            origin.turn_id,
            "plan",
            "the outing",
            ("vehicle",),
            ("train", "bus"),
            kind=ALTERNATIVES,
            choices=(("vehicle", ("train", "bus")),),
            plan_predicate="fictional-plan",
        )
        self.assertTrue(self.board.offer(note))
        return note

    def delivered(self, *, interrupted=False, text="Train or bus?"):
        notes = self.board.take(self.conversation.session_id, self.origin.turn_id)
        assistant = self.conversation.accept_turn(
            ConversationRole.ASSISTANT, text, interrupted=interrupted
        )
        return self.board.record_delivery(self.conversation, notes, assistant)

    def admit(self, owner):
        self.runtime._route.reset_mock()
        self.runtime.observe_turn(self.conversation, owner, object())
        self.runtime._route.assert_called_once()
        source = self.runtime._route.call_args.args[0]
        binding = TurnBinding(
            source.runtime_id, source.session_id, source.turn_id, source.digest, 1
        )
        return binding, source

    def snapshot(self, owner, binding, source, *, offered=()):
        return snapshot_for_turn(
            binding, source, self.board, self.conversation, owner, offered=offered
        )

    def respond(self, owner, intent, question_id):
        binding, source = self.admit(owner)
        snapshot = self.snapshot(owner, binding, source)
        plan = plan_response(
            snapshot, Assessment(binding, intent, question_id), current=binding
        )
        return source, plan

    def test_delivered_current_question_acknowledged(self):
        self.assertEqual(self.delivered(), (self.note.question_id,))
        owner = self.user("Yes, still deciding between those.")
        source, plan = self.respond(
            owner, "confirm_alternatives", self.note.question_id
        )
        self.assertEqual(source.clarification_ids, (self.note.question_id,))
        self.assertEqual(plan.action, "acknowledge_undecided")
        self.assertEqual(
            render_english(plan, current=plan.binding),
            "Understood. You're still deciding between train and bus.",
        )

    def test_dispatched_without_receipt_cannot_confirm(self):
        self.board.take(self.conversation.session_id)
        self.conversation.accept_turn(ConversationRole.ASSISTANT, "Understood.")
        owner = self.user("Yes, still deciding.")
        source, plan = self.respond(
            owner, "confirm_alternatives", self.note.question_id
        )
        self.assertEqual(source.clarification_ids, ())
        self.assertEqual(plan.action, "clarify")

    def test_interrupted_question_cannot_confirm(self):
        self.assertEqual(self.delivered(interrupted=True), ())
        owner = self.user("Yes.")
        source, plan = self.respond(
            owner, "confirm_alternatives", self.note.question_id
        )
        self.assertEqual(source.clarification_ids, ())
        self.assertEqual(plan.action, "clarify")

    def test_unrelated_reply_supersedes_question(self):
        self.delivered()
        self.user("What is the weather?")
        self.conversation.accept_turn(ConversationRole.ASSISTANT, "It is warm.")
        owner = self.user("Yes, still deciding.")
        source, plan = self.respond(
            owner, "confirm_alternatives", self.note.question_id
        )
        self.assertEqual(source.clarification_ids, ())
        self.assertEqual(plan.action, "clarify")

    def test_new_session_cannot_revive_old_question(self):
        self.delivered()
        self.conversation.close()
        self.conversation = ConversationSession()
        self.conversation.start()
        owner = self.user("Yes, still deciding between those.")
        source, plan = self.respond(
            owner, "confirm_alternatives", self.note.question_id
        )
        self.assertEqual(source.clarification_ids, ())
        self.assertEqual(plan.action, "clarify")
        self.assertIsNone(plan.question)

    def test_intervening_owner_turn_without_assistant_invalidates_reference(self):
        self.delivered()
        self.user("Something else.")
        owner = self.user("Yes.")
        binding, source = self.admit(owner)
        snapshot = self.snapshot(owner, binding, source)
        self.assertEqual(snapshot.answerable_ids, ())
        plan = plan_response(
            snapshot,
            Assessment(binding, "confirm_alternatives", self.note.question_id),
            current=binding,
        )
        self.assertEqual(plan.action, "clarify")

    def test_expired_origin_removed_from_response_snapshot(self):
        self.delivered()
        for _ in range(4):
            owner = self.user("Another topic.")
        binding, source = self.admit(owner)
        self.assertNotIn(self.origin.turn_id, {t.turn_id for t in source.turns})
        snapshot = self.snapshot(owner, binding, source)
        self.assertEqual(snapshot.questions, ())

    def test_board_close_and_replacement_invalidate_old_admission(self):
        self.delivered()
        owner = self.user("Yes.")
        binding, source = self.admit(owner)
        before = self.snapshot(owner, binding, source)
        self.assertEqual(len(before.questions), 1)
        self.board.close(self.note)
        replacement = self.offer(self.origin)
        self.assertNotEqual(replacement.question_id, self.note.question_id)
        after = self.snapshot(owner, binding, source)
        self.assertEqual(after.answerable_ids, (self.note.question_id,))
        plan = plan_response(
            after,
            Assessment(binding, "confirm_alternatives", self.note.question_id),
            current=binding,
        )
        self.assertEqual(plan.action, "clarify")

    def test_raw_new_activity_and_closed_session_block_old_snapshot(self):
        self.delivered()
        owner = self.user("Yes.")
        binding, source = self.admit(owner)
        self.snapshot(owner, binding, source)
        self.conversation.begin_user_activity()
        with self.assertRaises(ValueError):
            self.snapshot(owner, binding, source)
        self.conversation.close()
        with self.assertRaises(ValueError):
            self.snapshot(owner, binding, source)

    def test_fresh_offer_uses_board_take_once(self):
        binding, source = self.admit(self.origin)
        notes = self.board.take(self.conversation.session_id, self.origin.turn_id)
        first = self.snapshot(self.origin, binding, source, offered=notes)
        proposal = Assessment(binding, "fresh_alternatives", self.note.question_id)
        self.assertEqual(
            plan_response(first, proposal, current=binding).action, "ask_once"
        )
        second = self.board.take(self.conversation.session_id, self.origin.turn_id)
        self.assertEqual(second, [])
        snapshot = self.snapshot(self.origin, binding, source, offered=second)
        self.assertEqual(
            plan_response(snapshot, proposal, current=binding).action, "clarify"
        )

    def test_later_turn_and_revision_cannot_use_old_plan(self):
        self.delivered()
        owner = self.user("Yes.")
        binding, source = self.admit(owner)
        snapshot = self.snapshot(owner, binding, source)
        proposal = Assessment(binding, "confirm_alternatives", self.note.question_id)
        changed = replace(binding, revision=2)
        self.assertEqual(
            plan_response(snapshot, proposal, current=changed).action, "blocked"
        )
        self.user("New request.")
        with self.assertRaises(ValueError):
            self.snapshot(owner, binding, source)


if __name__ == "__main__":
    unittest.main()
