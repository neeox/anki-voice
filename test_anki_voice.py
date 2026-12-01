import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from math import log
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from anki_review import AnkiError
from anki_voice import (
    AUDIO_BLOCK,
    DEFAULT_THRESHOLD,
    PRACTICE_DECK,
    apply_command,
    listen,
    microphone_commands,
)


class CommandRecognitionTests(unittest.TestCase):
    def recognize(self, estimates, endpoints):
        recognizer = Mock()
        recognizer.is_ready.side_effect = [ready for _ in estimates for ready in (True, False)]
        recognizer.is_endpoint.side_effect = endpoints
        recognizer.get_result_all.side_effect = [
            SimpleNamespace(text=text, ys_probs=[log(score)]) for text, score in estimates
        ]
        recorder = SimpleNamespace(stdout=io.BytesIO(bytes(AUDIO_BLOCK.size * len(estimates))))
        matches = []
        with (
            redirect_stdout(io.StringIO()) as trace,
            self.assertRaisesRegex(RuntimeError, "microphone stream stopped"),
        ):
            matches.extend(
                microphone_commands(recognizer, recorder, DEFAULT_THRESHOLD, verbose=True)
            )
        return matches, trace.getvalue()

    def test_waits_for_complete_utterance(self):
        matches, trace = self.recognize([("GOOD", 0.9), ("GOOD MORNING", 0.9)], [False, True])
        self.assertEqual(matches, [])
        self.assertIn("Skipped 'good morning': no matching command.", trace)

    def test_accepts_exact_words_and_numbers_at_endpoint(self):
        matches, _ = self.recognize(
            [("TURN", 0.18), (" 3. ", 0.19), ("GOOD", 0.7), ("UNDO", 0.6)],
            [True, True, True, True],
        )
        self.assertEqual(matches, ["turn", "three", "good", "undo"])

    def test_reports_weak_match_in_verbose_mode(self):
        matches, trace = self.recognize([("EASY", 0.12)], [True])
        self.assertEqual(matches, [])
        self.assertIn("Skipped 'easy': confidence 0.12 < 0.15.", trace)


class ListenTests(unittest.TestCase):
    def listen(self, spoken, *, apply=None, dry_run=False):
        args = SimpleNamespace(
            deck=PRACTICE_DECK,
            dry_run=dry_run,
            mic=None,
            threshold=DEFAULT_THRESHOLD,
            verbose=True,
        )
        with (
            patch("anki_voice.shutil.which", return_value="/usr/bin/pw-record"),
            patch("anki_voice.load_recognizer"),
            patch("anki_voice.subprocess.Popen"),
            patch("anki_voice.microphone_commands", return_value=iter(spoken)),
            patch("anki_voice.apply_command", side_effect=apply) as apply_mock,
            redirect_stdout(io.StringIO()) as output,
        ):
            listen(args)
        commands = [applied.args[1] for applied in apply_mock.call_args_list]
        return commands, output.getvalue()

    def test_digit_words_route_to_the_matching_rating(self):
        for word, rating in (
            ("one", "again"),
            ("two", "hard"),
            ("three", "good"),
            ("four", "easy"),
        ):
            with self.subTest(word=word):
                commands, output = self.listen([word])
                self.assertEqual(commands, [rating])
                self.assertIn(f"Heard {word!r} → {rating}.", output)

    def test_verbose_dry_run_reports_match_without_dispatching(self):
        commands, output = self.listen(["three"], dry_run=True)
        self.assertEqual(commands, [])
        self.assertIn("Heard 'three' → good.", output)

    def test_busy_anki_queues_pause_and_resume_and_drops_other_commands(self):
        release = Event()

        def spoken():
            yield from ("good", "turn", "pause", "easy", "resume")
            release.set()

        def apply(reviewer, command, *, verbose):
            if command == "good":
                release.wait(5)

        commands, output = self.listen(spoken(), apply=apply)
        self.assertEqual(commands, ["good", "pause", "resume"])
        self.assertEqual(output.count("Anki is still processing."), 2)


class ApplyCommandTests(unittest.TestCase):
    def apply(self, *, verbose=False, paused=False, **handle):
        reviewer = Mock(paused=paused, last_rating="rating")
        reviewer.handle = Mock(**handle)
        with (
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()) as errors,
        ):
            apply_command(reviewer, "good", verbose=verbose)
        return reviewer, output.getvalue(), errors.getvalue()

    def test_prints_result(self):
        _, output, _ = self.apply(return_value="Rated good.")
        self.assertRegex(output, r"Rated good\. \[\d+ ms after detection\]")

    def test_verbose_explains_skipped_command(self):
        _, output, _ = self.apply(verbose=True, paused=True, return_value=None)
        self.assertIn("Skipped 'good': voice review is paused.", output)

    def test_reports_anki_error(self):
        _, output, errors = self.apply(side_effect=AnkiError("Stale card"))
        self.assertEqual(output, "")
        self.assertEqual(errors, "Anki: Stale card\n")

    def test_reports_unexpected_error_and_clears_undo(self):
        reviewer, _, errors = self.apply(side_effect=KeyError("card"))
        self.assertIn("unexpected KeyError during 'good': 'card'", errors)
        self.assertIsNone(reviewer.last_rating)
