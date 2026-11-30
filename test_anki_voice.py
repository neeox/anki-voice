import io
import unittest
from contextlib import redirect_stdout
from math import log
from types import SimpleNamespace
from unittest.mock import Mock, patch

from anki_voice import AUDIO_BLOCK, DEFAULT_THRESHOLD, PRACTICE_DECK, listen, microphone_commands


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


class SpokenRatingsTests(unittest.TestCase):
    def test_digit_words_route_to_the_matching_rating(self):
        for word, rating in (
            ("one", "again"),
            ("two", "hard"),
            ("three", "good"),
            ("four", "easy"),
        ):
            with (
                self.subTest(word=word),
                patch("anki_voice.shutil.which", return_value="/usr/bin/pw-record"),
                patch("anki_voice.load_recognizer"),
                patch("anki_voice.subprocess.Popen"),
                patch("anki_voice.microphone_commands", return_value=iter([word])),
                patch("anki_voice.apply_command") as apply,
                redirect_stdout(io.StringIO()) as log,
            ):
                args = SimpleNamespace(
                    deck=PRACTICE_DECK,
                    dry_run=False,
                    mic=None,
                    threshold=DEFAULT_THRESHOLD,
                    verbose=True,
                )
                listen(args)
                apply.assert_called_once()
                self.assertEqual(apply.call_args.args[1], rating)
                self.assertIn(f"Heard {word!r} → {rating}.", log.getvalue())

    def test_verbose_dry_run_reports_match_without_dispatching(self):
        with (
            patch("anki_voice.shutil.which", return_value="/usr/bin/pw-record"),
            patch("anki_voice.load_recognizer"),
            patch("anki_voice.subprocess.Popen"),
            patch("anki_voice.microphone_commands", return_value=iter(["three"])),
            patch("anki_voice.apply_command") as apply,
            redirect_stdout(io.StringIO()) as log,
        ):
            args = SimpleNamespace(
                deck=PRACTICE_DECK,
                dry_run=True,
                mic=None,
                threshold=DEFAULT_THRESHOLD,
                verbose=True,
            )
            listen(args)
            apply.assert_not_called()
            self.assertIn("Heard 'three' → good.", log.getvalue())
