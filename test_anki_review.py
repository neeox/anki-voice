import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError, URLError

from anki_review import PRACTICE_DECK, AnkiClient, AnkiError, VoiceReview


def reviewer_state(side="question", card_id="123", deck=PRACTICE_DECK):
    return {
        "active": card_id is not None,
        "card": {"id": card_id, "deck": {"name": deck}} if card_id else None,
        "side": side,
        "stateToken": "card token",
        "answers": [{"rating": name} for name in ("again", "hard", "good", "easy")],
    }


class AnkiOperationTests(unittest.TestCase):
    def test_verbose_prints_request_and_omits_credentials(self):
        client = AnkiClient("private-api-key", verbose=True)
        reply = {"id": 1, "result": {"operationId": "job"}}
        client.opener = Mock()
        client.opener.open.return_value = io.BytesIO(json.dumps(reply).encode("utf-8"))
        log = io.StringIO()

        with redirect_stderr(log):
            client.call("reviewer.answer", stateToken="private-state-token", rating="good")

        request = client.opener.open.call_args.args[0]
        self.assertEqual(json.loads(request.data)["params"]["stateToken"], "private-state-token")
        self.assertIn('"method": "reviewer.answer"', log.getvalue())
        self.assertIn('"rating": "good"', log.getvalue())
        self.assertIn('"stateToken": "<redacted>"', log.getvalue())
        self.assertNotIn("private-api-key", log.getvalue())
        self.assertNotIn("private-state-token", log.getvalue())

    def test_polls_ticket_without_state_until_operation_completes(self):
        client = AnkiClient()
        finished = {"state": "succeeded", "result": {"cardId": "123"}}
        client.call = Mock(side_effect=[{"operationId": "job"}, {"state": "running"}, finished])

        self.assertEqual(client.perform("reviewer.answer", rating="good"), finished)
        self.assertEqual(
            client.call.call_args_list,
            [
                call("reviewer.answer", rating="good"),
                call("operations.get", operationId="job"),
                call("operations.get", operationId="job"),
            ],
        )

    def test_reports_failed_operation_and_never_resubmits_it(self):
        client = AnkiClient()
        client.call = Mock(
            side_effect=[
                {"operationId": "job"},
                {"state": "failed", "error": {"message": "Stale card"}},
            ]
        )

        with self.assertRaisesRegex(AnkiError, "Stale card"):
            client.perform("reviewer.answer", rating="good")
        self.assertEqual(client.call.call_count, 2)

    def test_stops_polling_after_deadline(self):
        client = AnkiClient()
        client.call = Mock(side_effect=[{"operationId": "job"}, {"state": "running"}])

        with (
            patch("anki_review.monotonic", side_effect=[0, 1, 3]),
            patch("anki_review.sleep"),
            self.assertRaisesRegex(AnkiError, "still processing"),
        ):
            client.perform("reviewer.answer", rating="good")
        self.assertEqual(client.call.call_count, 2)

    def test_reports_transport_errors(self):
        http_error = HTTPError("url", 401, "Unauthorized", {}, io.BytesIO())
        self.addCleanup(http_error.close)
        for error, message in (
            (http_error, "HTTP 401"),
            (URLError("refused"), "unavailable"),
            (TimeoutError(), "unavailable"),
        ):
            with self.subTest(error=error):
                client = AnkiClient()
                client.opener = Mock()
                client.opener.open.side_effect = error
                with self.assertRaisesRegex(AnkiError, message):
                    client.call("reviewer.get")

    def test_reports_unusable_replies(self):
        for body, message in (
            (b"not json", "invalid response"),
            (b"[]", "unexpected response"),
            (b'{"id": 2, "result": {}}', "unexpected response"),
            (b'{"id": 1, "error": {"message": "Stale card"}}', "Stale card"),
            (b'{"id": 1, "result": null}', "unexpected result"),
        ):
            with self.subTest(body=body):
                client = AnkiClient()
                client.opener = Mock()
                client.opener.open.return_value = io.BytesIO(body)
                with self.assertRaisesRegex(AnkiError, message):
                    client.call("reviewer.get")


class VoiceReviewTests(unittest.TestCase):
    def setUp(self):
        self.anki = Mock(spec=AnkiClient)
        self.review = VoiceReview(self.anki)

    def test_turn_uses_the_current_card_token(self):
        self.anki.call.return_value = reviewer_state()

        self.assertEqual(self.review.handle("turn"), "Answer shown.")
        self.anki.call.assert_has_calls(
            [call("reviewer.get"), call("reviewer.showAnswer", stateToken="card token")]
        )

    def test_rating_requires_answer_side_and_selected_deck(self):
        for state in (reviewer_state(), reviewer_state("answer", deck="Another deck")):
            with self.subTest(state=state):
                self.anki.call.return_value = state
                self.review.handle("good")
                self.anki.perform.assert_not_called()

    def test_restores_previous_card_when_anki_delays_refresh(self):
        for successor in (reviewer_state(card_id="456"), reviewer_state("none", None)):
            with self.subTest(successor=successor):
                self.anki.reset_mock()
                self.anki.call.side_effect = [
                    reviewer_state("answer"),
                    successor,
                    successor,
                    {"id": "789"},
                    {"id": None},
                    successor,
                    reviewer_state(),
                ]
                self.anki.perform.return_value = {
                    "result": {"cardId": "123", "reviewId": "789"},
                    "session": "session",
                }

                self.assertEqual(self.review.handle("good"), "Rated good.")
                self.assertEqual(
                    self.review.handle("undo"), "Rating undone. Previous card restored."
                )
                self.assertEqual(
                    self.anki.perform.call_args_list,
                    [
                        call("reviewer.answer", stateToken="card token", rating="good"),
                        call("collection.undo", session="session"),
                        call(
                            "application.navigate",
                            view="review",
                            deck={"name": PRACTICE_DECK},
                            session="session",
                        ),
                    ],
                )
                self.assertIn("after a voice rating", self.review.handle("undo"))

    def test_undo_skips_a_newer_rating(self):
        following = reviewer_state(card_id="456")
        self.anki.call.side_effect = [
            reviewer_state("answer"),
            following,
            following,
            {"id": "newer"},
        ]
        self.anki.perform.return_value = {
            "result": {"cardId": "123", "reviewId": "789"},
            "session": "session",
        }

        self.review.handle("good")
        self.assertIn("review state changed", self.review.handle("undo"))
        self.anki.perform.assert_called_once_with(
            "reviewer.answer", stateToken="card token", rating="good"
        )

    def test_pause_ignores_commands_until_resume(self):
        self.review.handle("pause")
        self.assertIsNone(self.review.handle("turn"))
        self.anki.call.assert_not_called()
        self.review.handle("resume")
        self.assertFalse(self.review.paused)


if __name__ == "__main__":
    unittest.main()
