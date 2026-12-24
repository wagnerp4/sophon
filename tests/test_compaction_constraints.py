"""User-stated constraints survive compaction: pinned in code, verbatim, across repeated folds."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.turn_budget import TurnBudget, fit_request
from processing.text.context.builder import build_messages_for_model
from processing.text.context.compact import (
    PINNED_HEADING,
    SUMMARY_MARK,
    apply_summary,
    pin_summary,
    pinned_in,
    render_pinned,
    split_prefix_tail,
    summary_messages,
    user_constraints,
)

FIRST_CONSTRAINT = "Never touch the vault."
SECOND_CONSTRAINT = "Do not change the public API."
THIRD_CONSTRAINT = "Don't skip the lint step."
BIG_ANSWER = (
    "old " * 1000
)  # about 1,000 tokens, enough to force a fold in a 1,000-token window


def _section(note: str) -> str:
    """The pinned block of a note, from its heading to the end."""
    return note[note.index(PINNED_HEADING) :]


class PinnedConstraintExtractionTests(unittest.TestCase):
    def test_constraint_sentences_are_taken_verbatim_from_user_turns_only(self) -> None:
        messages = [
            {"role": "system", "content": "Never edit system text."},
            {
                "role": "user",
                "content": "Refactor it. Never touch the vault.\n\nKeep it simple.",
            },
            {"role": "assistant", "content": "Do not change the public API."},
            {
                "role": "user",
                "content": f"{SUMMARY_MARK}\n- Never mention this in a note.",
            },
            {"role": "user", "content": "```\nalways echo this\n```"},
            {"role": "user", "content": "Don't skip the lint step."},
        ]
        self.assertEqual(
            user_constraints(messages),
            [FIRST_CONSTRAINT, "Don't skip the lint step."],
        )

    def test_pinned_lines_round_trip_byte_for_byte(self) -> None:
        pins = [FIRST_CONSTRAINT, 'Quote "inside" stays.']
        self.assertEqual(pinned_in(render_pinned(pins)), pins)


class PinSummaryTests(unittest.TestCase):
    def test_model_constraints_section_is_replaced_by_the_pinned_block(self) -> None:
        prefix = [{"role": "user", "content": f"{FIRST_CONSTRAINT} Plan the split."}]
        model_text = (
            "Decisions: split the refactor in two.\n\n"
            f'{PINNED_HEADING}\n- "Please avoid the vault entirely"\n\nTODO: write tests.'
        )
        pinned = pin_summary(model_text, prefix)
        self.assertNotIn("avoid the vault entirely", pinned)
        self.assertIn("TODO: write tests.", pinned)
        self.assertTrue(pinned.endswith(render_pinned([FIRST_CONSTRAINT])))

    def test_no_constraints_leaves_the_summary_unchanged(self) -> None:
        prefix = [{"role": "user", "content": "Add a logo."}]
        self.assertEqual(pin_summary("Decisions: none.", prefix), "Decisions: none.")

    def test_summarizer_is_told_not_to_write_the_section(self) -> None:
        text = summary_messages([{"role": "user", "content": "hi"}])[1]["content"]
        self.assertIn(f"Do not write a '{PINNED_HEADING}' section", text)


class ScriptedCompactionTests(unittest.TestCase):
    def test_constraint_stated_early_survives_two_compactions_byte_identical(
        self,
    ) -> None:
        conversation = [
            {
                "role": "user",
                "content": f"{FIRST_CONSTRAINT} {SECOND_CONSTRAINT} Start the refactor.",
            },
            {"role": "assistant", "content": "Starting with the lexer."},
            {"role": "user", "content": "Now the parser."},
            {"role": "assistant", "content": "Parser done."},
            {"role": "user", "content": "Summarize the status."},
        ]

        # First compaction: the summarizer paraphrases the constraints and drops the quotes.
        prefix, tail = split_prefix_tail(conversation, keep=1)
        first_model = (
            "Decisions: lexer, then parser.\nConstraints: no vault edits, keep the API."
        )
        self.assertIn(
            "Summarize this conversation", summary_messages(prefix)[1]["content"]
        )
        first_note = apply_summary(pin_summary(first_model, prefix), tail)[0]["content"]
        first_section = _section(first_note)
        self.assertIn(f'- "{FIRST_CONSTRAINT}"\n- "{SECOND_CONSTRAINT}"', first_section)
        self.assertNotIn("no vault edits", first_section)

        # More turns, then the second compaction: the summarizer mutates the pinned section.
        later = [
            {"role": "user", "content": first_note},
            *tail,
            {"role": "assistant", "content": "Ran the tests."},
            {
                "role": "user",
                "content": f"{THIRD_CONSTRAINT} Then write the changelog.",
            },
            {"role": "assistant", "content": "Changelog drafted."},
            {"role": "user", "content": "Ship it."},
        ]
        prefix_2, tail_2 = split_prefix_tail(later, keep=1)
        second_model = (
            "Decisions: lexer, parser, changelog.\n\n"
            f'{PINNED_HEADING}\n- "Never touch the vault, not even read it."\n'
        )
        second_note = apply_summary(pin_summary(second_model, prefix_2), tail_2)[0][
            "content"
        ]

        # The first constraints are carried byte-identical; the new one is appended once.
        self.assertEqual(
            pinned_in(second_note),
            [FIRST_CONSTRAINT, SECOND_CONSTRAINT, THIRD_CONSTRAINT],
        )
        self.assertTrue(_section(second_note).startswith(first_section))
        self.assertIn(f'- "{FIRST_CONSTRAINT}"\n', second_note)
        self.assertNotIn("not even read it", second_note)
        self.assertEqual(second_note.count(f'- "{FIRST_CONSTRAINT}"'), 1)

    def test_in_turn_fold_carries_the_constraint_the_same_way(self) -> None:
        window, reserve = 1000, 0
        summaries: list[str] = []

        def in_turn_summary(prefix: list[dict[str, object]]) -> str:
            # Stands in for the in-turn summarizer: the model keeps no constraints at all.
            text = pin_summary("Decisions: keep going.", [dict(m) for m in prefix])
            summaries.append(text)
            return text

        budget = TurnBudget(
            context_length=window, reserve=reserve, summarize=in_turn_summary
        )
        state = SimpleNamespace()
        messages = [
            {"role": "user", "content": f"{FIRST_CONSTRAINT} Start."},
            {"role": "assistant", "content": BIG_ANSWER},
            {"role": "user", "content": "go"},
        ]
        first = fit_request(state, messages, budget).messages
        self.assertEqual(len(summaries), 1)
        first_note = str(first[0]["content"])
        self.assertTrue(first_note.startswith(SUMMARY_MARK))

        again = [
            *first,
            {"role": "assistant", "content": BIG_ANSWER},
            {"role": "user", "content": f"{THIRD_CONSTRAINT} Continue."},
        ]
        second = fit_request(state, again, budget).messages
        self.assertEqual(len(summaries), 2)
        second_note = str(second[0]["content"])

        self.assertEqual(pinned_in(first_note), [FIRST_CONSTRAINT])
        self.assertEqual(pinned_in(second_note), [FIRST_CONSTRAINT])
        self.assertTrue(_section(second_note).startswith(_section(first_note)))
        # The newest turn is kept verbatim in the tail; it is pinned once a later fold drops it.
        self.assertEqual(second[-1], again[-1])


class RestatementTests(unittest.TestCase):
    def _note_history(self, question: str) -> list[dict]:
        note = apply_summary(
            pin_summary(
                "Decisions: start.", [{"role": "user", "content": FIRST_CONSTRAINT}]
            ),
            [],
        )[0]["content"]
        return [
            {"role": "user", "content": note},
            {"role": "assistant", "content": "Understood."},
            {"role": "user", "content": question},
        ]

    def test_pins_are_restated_in_the_last_user_turn_and_the_prefix_is_unchanged(
        self,
    ) -> None:
        first = build_messages_for_model(
            self._note_history("question one"), system_text="SYSTEM", stable_prefix=True
        ).messages
        second = build_messages_for_model(
            self._note_history("question two"), system_text="SYSTEM", stable_prefix=True
        ).messages

        last = str(first[-1]["content"])
        self.assertIn(
            f'Constraints in force (restated from the summary):\n- "{FIRST_CONSTRAINT}"',
            last,
        )
        self.assertTrue(last.endswith("question one"))
        self.assertEqual(
            [m for m in first[:-1] if "restated" in str(m.get("content"))], []
        )
        # Only the last user turn differs between the two requests, so the prefix is identical.
        self.assertEqual(
            json.dumps(first[:-1], sort_keys=True),
            json.dumps(second[:-1], sort_keys=True),
        )

    def test_without_a_summary_nothing_is_restated(self) -> None:
        history = [{"role": "user", "content": "plain question"}]
        built = build_messages_for_model(
            history, system_text="SYSTEM", stable_prefix=True
        )
        self.assertNotIn("restated", str(built.messages[-1]["content"]))
        self.assertNotIn("constraints", built.injected_blocks)

    def test_without_the_stable_prefix_the_restatement_is_a_system_message(
        self,
    ) -> None:
        built = build_messages_for_model(
            self._note_history("question"), system_text="SYSTEM", stable_prefix=False
        )
        restated = [m for m in built.messages if "restated" in str(m.get("content"))]
        self.assertEqual(restated[0]["role"], "system")
        self.assertIn("constraints", built.injected_blocks)


if __name__ == "__main__":
    unittest.main()
