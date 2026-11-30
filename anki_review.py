"""Connect spoken commands to AnkiConnect's live reviewer."""

import json
import sys
from dataclasses import dataclass
from http.client import HTTPException
from itertools import count
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

PRACTICE_DECK = "Anki Voice Practice"
RATINGS = ("again", "hard", "good", "easy")
COMMANDS = ("start review", "turn", *RATINGS, "undo", "pause", "resume")
API_URL = "http://127.0.0.1:8765/api/v1"


class AnkiError(RuntimeError):
    pass


class AnkiClient:
    def __init__(self, api_key=None, *, verbose=False):
        self.opener = build_opener(ProxyHandler({}))
        self.verbose = verbose
        self.headers = {"Content-Type": "application/json"}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"
        self.request_ids = count(1)

    def call(self, method, **params):
        request_id = next(self.request_ids)
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        body = json.dumps(payload).encode("utf-8")
        if self.verbose:
            visible_params = {
                key: "<redacted>" if key in ("session", "stateToken") else value
                for key, value in params.items()
            }
            visible_payload = {**payload, "params": visible_params}
            print(f"POST {API_URL} {json.dumps(visible_payload)}", file=sys.stderr, flush=True)
        started = monotonic()
        request = Request(API_URL, body, self.headers)
        try:
            with self.opener.open(request, timeout=1.5) as response:
                reply = json.load(response)
        except HTTPError as error:
            raise AnkiError(f"AnkiConnect returned HTTP {error.code}.") from error
        except (OSError, HTTPException) as error:
            raise AnkiError("AnkiConnect is unavailable. Check that Anki is open.") from error
        except ValueError as error:
            raise AnkiError("AnkiConnect returned an invalid response.") from error

        if not isinstance(reply, dict) or reply.get("id") != request_id:
            raise AnkiError("AnkiConnect returned an unexpected response.")
        if reply.get("error"):
            raise AnkiError(reply["error"]["message"])
        result = reply.get("result")
        if not isinstance(result, dict):
            raise AnkiError("AnkiConnect returned an unexpected result. Anki Voice uses /api/v1.")
        if self.verbose:
            elapsed = (monotonic() - started) * 1_000
            outcome = result.get("state")
            status = f"OK ({outcome})" if outcome else "OK"
            print(f"AnkiConnect {method}: {status} [{elapsed:.0f} ms]", file=sys.stderr, flush=True)
        return result

    def perform(self, method, **params):
        ticket = self.call(method, **params)
        operation_id = ticket["operationId"]
        deadline = monotonic() + 3
        while monotonic() < deadline:
            operation = self.call("operations.get", operationId=operation_id)
            state = operation["state"]
            if state == "succeeded":
                return operation
            if state in ("failed", "cancelled"):
                raise AnkiError(operation["error"]["message"])
            sleep(0.02)
        raise AnkiError("Anki is still processing the command. Check the review screen.")


@dataclass(frozen=True)
class VoiceRating:
    card_id: str
    review_id: str
    session: str
    next_card_id: str | None


class VoiceReview:
    def __init__(self, anki, deck=PRACTICE_DECK):
        self.anki = anki
        self.deck = deck
        self.paused = False
        self.last_rating = None

    def handle(self, command):
        if command == "pause":
            self.paused = True
            self.last_rating = None
            return "Paused. Say resume to continue."
        if command == "resume":
            self.paused = False
            return "Listening."
        if self.paused or command not in COMMANDS:
            return None

        try:
            if command == "start review":
                self.last_rating = None
                self.open_deck()
                if self.anki.call("reviewer.get")["active"]:
                    return f"Reviewing {self.deck}."
                return f"Anki has no cards ready in {self.deck}."
            if command == "undo":
                return self.undo_rating()
            return self.review_card(command)
        except AnkiError:
            self.last_rating = None
            raise

    def open_deck(self, **params):
        self.anki.perform("application.navigate", view="review", deck={"name": self.deck}, **params)

    def review_card(self, command):
        state = self.anki.call("reviewer.get")
        card = state["card"]
        if not state["active"] or not self.in_selected_deck(card):
            return f"Say start review to open {self.deck}."

        token = state["stateToken"]
        if command == "turn":
            if state["side"] != "question":
                return None
            self.anki.call("reviewer.showAnswer", stateToken=token)
            return "Answer shown."

        if state["side"] != "answer":
            return "Say turn to reveal the answer first."
        if command not in {answer["rating"] for answer in state["answers"]}:
            return "Choose one of the ratings Anki is showing."

        self.last_rating = None
        operation = self.anki.perform("reviewer.answer", stateToken=token, rating=command)
        result = operation["result"]
        review_id, session = result["reviewId"], operation["session"]
        message = f"Rated {command}."
        if result["cardId"] != card["id"] or not review_id or not session:
            return message

        try:
            next_state = self.anki.call("reviewer.get", session=session)
        except AnkiError:
            return f"{message} Use Anki’s Undo menu to correct this rating."
        following_card = next_state["card"]
        if not following_card or self.in_selected_deck(following_card):
            self.last_rating = VoiceRating(card["id"], review_id, session, self.card_id(next_state))
        return message

    def undo_rating(self):
        rating = self.last_rating
        self.last_rating = None
        if rating is None:
            return "Undo is available right after a voice rating."

        state = self.anki.call("reviewer.get", session=rating.session)
        latest = self.anki.call("reviews.getLatestId", session=rating.session)
        if self.card_id(state) != rating.next_card_id or latest["id"] != rating.review_id:
            return (
                "Anki’s review state changed. Voice undo is available after the next voice rating."
            )

        self.anki.perform("collection.undo", session=rating.session)
        latest_for_card = self.anki.call(
            "reviews.getLatestId", cardIds=[rating.card_id], session=rating.session
        )
        if latest_for_card["id"] == rating.review_id:
            return "Anki’s undo history changed. Check the review screen."

        restored = self.anki.call("reviewer.get", session=rating.session)
        restored_card_id = self.card_id(restored)
        # Anki can defer its reviewer refresh until its main window has focus.
        if restored_card_id != rating.card_id and (
            not restored["active"] or self.in_selected_deck(restored["card"])
        ):
            self.open_deck(session=rating.session)
            restored_card_id = self.card_id(self.anki.call("reviewer.get", session=rating.session))
        if restored_card_id == rating.card_id:
            return "Rating undone. Previous card restored."
        return "Anki completed Undo. Check the review screen."

    def in_selected_deck(self, card):
        name = card["deck"]["name"].casefold()
        deck = self.deck.casefold()
        return name == deck or name.startswith(f"{deck}::")

    @staticmethod
    def card_id(state):
        return state["card"]["id"] if state["active"] else None
