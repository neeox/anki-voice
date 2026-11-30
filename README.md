# Anki Voice

Anki Voice listens for a few English commands and controls the Anki Desktop reviewer through AnkiConnect. Speech recognition runs on the CPU with sherpa-onnx and PipeWire.

## Try it with the practice deck

Open Anki, then run this from the project directory.

```sh
./anki-voice
```

The first run installs the Python dependencies in `.venv` and downloads the English model to `.models`. Subsequent review sessions run offline.

| Say | Action |
| --- | --- |
| **Start review** | Open **Anki Voice Practice**, which has six sample cards. |
| **Turn** | Reveal the answer. |
| **Again** or **one** | Rate the visible answer Again. |
| **Hard** or **two** | Rate it Hard. |
| **Good** or **three** | Rate it Good. |
| **Easy** or **four** | Rate it Easy. |
| **Undo** | Undo the latest voice rating and go back to that card. |
| **Pause**, then **Resume** | Suspend and resume the controls. The listener stays ready to hear **Resume**. |

Try **turn → good → undo → turn → hard** after starting the practice review. Voice undo uses the current Anki undo entry and checks the latest review before proceeding. Say **pause** before editing notes or changing decks manually. Pausing clears the listener’s undo target.

## Microphone and deck options

- Run `./anki-voice --dry-run` to see which commands your microphone picks up.
- Run `./anki-voice --verbose` to see the estimated speech, matched or skipped commands, and AnkiConnect requests. Combine it with `--dry-run` to test speech with the Anki actions disabled.
- For a different deck, run `./anki-voice --deck "Your Deck Name"` and say **start review**.
- For a different microphone, pass its PipeWire node name or serial with `--mic`.
- Say each command at your regular pace and pause briefly between commands. Use `--threshold` in dry-run mode to tune how strong a match must be. The default is `0.15`.
- The terminal shows how long Anki took after the command was detected. The time from the end of the spoken word also includes microphone capture and recognition.

Anki Voice uses the AnkiConnect endpoint at `127.0.0.1:8765/api/v1`. If you enabled an API key, set `ANKI_CONNECT_API_KEY` in the launch environment.
