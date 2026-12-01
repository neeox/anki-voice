# Anki Voice

Anki Voice is a Linux CLI for hands-free Anki Desktop review. It captures audio with PipeWire and recognizes a small set of English commands locally on the CPU with sherpa-onnx.

## Repository layout

- `anki-voice` launches the CLI with `uv` and holds the single-instance lock.
- `anki_voice.py` handles the CLI, model loading, microphone capture, and command recognition.
- `anki_review.py` handles AnkiConnect JSON-RPC requests and the reviewer state, including ratings and undo.
- `test_anki_voice.py` covers recognition and command dispatch. `test_anki_review.py` covers AnkiConnect and reviewer behavior.

## Development

Use Python 3.10 or newer. Manage dependencies with `uv` and keep `pyproject.toml` and the generated `uv.lock` in sync when dependencies change. Ruff handles linting and formatting.

```sh
uv sync
uv run python -m unittest
uv run ruff check .
uv run ruff format --check .
```

The unit tests mock the microphone and AnkiConnect, so they can run without a live desktop session. For microphone diagnostics, run `./anki-voice --dry-run --verbose`. Use the **Anki Voice Practice** deck for manual tests that change review state.

## Behavior to preserve

- Keep short commands responsive. Recognize complete utterances and match them against the supported commands before dispatching. Keep audio decoding independent of Anki requests.
- Preserve the spoken and digit aliases for ratings. One or `1` means Again, two or `2` means Hard, three or `3` means Good, and four or `4` means Easy.
- Send reviewer requests to the local AnkiConnect `/api/v1` endpoint. Check the current deck and card side, use the current state token, and confirm each asynchronous operation before treating it as complete.
- Limit voice undo to the last voice rating in the same reviewer session. Check that the latest review and current card still match before undoing.
- Keep `--dry-run` limited to recognition output. Keep verbose request logs useful while redacting the API key, session, and state token.
