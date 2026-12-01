"""Listen for a fixed set of commands with sherpa-onnx and PipeWire."""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from math import exp
from pathlib import Path
from statistics import fmean
from struct import Struct
from time import monotonic
from urllib.request import urlopen

from anki_review import COMMANDS, PRACTICE_DECK, RATINGS, AnkiClient, AnkiError, VoiceReview

MODEL_NAME = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
MODEL_URL = (
    f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{MODEL_NAME}.tar.bz2"
)
MODEL_DIR = Path(__file__).resolve().parent / ".models" / MODEL_NAME
MODEL_FILES = {
    "tokens": "tokens.txt",
    **{
        part: f"{part}-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        for part in ("encoder", "decoder", "joiner")
    },
}
MODEL_ASSETS = ("bpe.model", *MODEL_FILES.values())
SAMPLE_RATE = 16_000
AUDIO_BLOCK = Struct("=320f")  # 20 ms of mono float audio
DEFAULT_THRESHOLD = 0.15
NUMBER_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four"}
SPOKEN_COMMANDS = {command: command for command in COMMANDS} | dict(
    zip(NUMBER_WORDS.values(), RATINGS, strict=True)
)


def ensure_model():
    if all((MODEL_DIR / name).is_file() for name in MODEL_ASSETS):
        return

    print("Downloading the English command model.", flush=True)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    # Read only the model assets used by the listener, and publish complete files.
    with tempfile.TemporaryDirectory(dir=MODEL_DIR.parent) as path:
        staging = Path(path)
        with (
            urlopen(MODEL_URL, timeout=30) as response,
            tarfile.open(fileobj=response, mode="r|bz2") as archive,
        ):
            for member in archive:
                name = Path(member.name).name
                if not member.isfile() or name not in MODEL_ASSETS:
                    continue
                source = archive.extractfile(member)
                if source is None:
                    raise RuntimeError(f"Could not read {name!r} from the English model download.")
                with source, (staging / name).open("wb") as destination:
                    shutil.copyfileobj(source, destination)
        if not all((staging / name).is_file() for name in MODEL_ASSETS):
            raise RuntimeError("The download did not contain all the English model files.")
        for name in MODEL_ASSETS:
            (staging / name).replace(MODEL_DIR / name)


def load_recognizer():
    # Keep --help usable before the speech dependencies are installed.
    import sentencepiece
    import sherpa_onnx

    ensure_model()
    tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(MODEL_DIR / "bpe.model"))
    known_tokens = {
        line.rsplit(maxsplit=1)[0]
        for line in (MODEL_DIR / MODEL_FILES["tokens"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    with tempfile.TemporaryDirectory() as path:
        hotwords = Path(path) / "commands.txt"
        with hotwords.open("w", encoding="utf-8") as output:
            for spoken in SPOKEN_COMMANDS:
                tokens = tokenizer.encode(spoken.upper(), out_type=str)
                if not tokens or any(
                    token == "<unk>" or token not in known_tokens for token in tokens
                ):
                    raise RuntimeError(f"The English model could not encode {spoken!r}.")
                output.write(" ".join(tokens) + "\n")

        return sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(MODEL_DIR / MODEL_FILES["tokens"]),
            encoder=str(MODEL_DIR / MODEL_FILES["encoder"]),
            decoder=str(MODEL_DIR / MODEL_FILES["decoder"]),
            joiner=str(MODEL_DIR / MODEL_FILES["joiner"]),
            decoding_method="modified_beam_search",
            hotwords_file=str(hotwords),
            hotwords_score=1.2,
            num_threads=1,
            provider="cpu",
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=0.9,
            rule2_min_trailing_silence=0.16,
        )


def microphone_commands(recognizer, recorder, threshold, *, verbose=False):
    stream = recognizer.create_stream()
    previous_text = ""
    while audio := recorder.stdout.read(AUDIO_BLOCK.size):
        if len(audio) != AUDIO_BLOCK.size:
            break
        stream.accept_waveform(SAMPLE_RATE, AUDIO_BLOCK.unpack(audio))
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
            endpoint = recognizer.is_endpoint(stream)
            if not endpoint and not verbose:
                continue

            result = recognizer.get_result_all(stream)
            words = " ".join(result.text.lower().strip(" .!?\t\n").split())
            if verbose and words and words != previous_text:
                print(f"Speech estimate: {words!r}", flush=True)
            previous_text = words
            if not endpoint:
                continue

            recognizer.reset(stream)
            previous_text = ""
            spoken = NUMBER_WORDS.get(words, words)
            if spoken not in SPOKEN_COMMANDS:
                if verbose and words:
                    print(f"Skipped {words!r}: no matching command.", flush=True)
                continue

            # Sherpa returns a log probability for each emitted token.
            confidence = exp(fmean(result.ys_probs)) if result.ys_probs else 0.0
            if confidence >= threshold:
                yield spoken
            elif verbose:
                print(
                    f"Skipped {words!r}: confidence {confidence:.2f} < {threshold:.2f}.",
                    flush=True,
                )
    raise RuntimeError("The microphone stream stopped. Check your PipeWire input device.")


def apply_command(reviewer, command, *, verbose=False):
    started = monotonic()
    try:
        message = reviewer.handle(command)
    except AnkiError as error:
        print(f"Anki: {error}", file=sys.stderr, flush=True)
        return
    except Exception as error:  # noqa: BLE001
        # Report failures now and keep listening. The review state is unknown, so drop undo.
        reviewer.last_rating = None
        print(
            f"Anki: unexpected {type(error).__name__} during {command!r}: {error}",
            file=sys.stderr,
            flush=True,
        )
        return
    if message:
        elapsed = (monotonic() - started) * 1_000
        print(f"{message} [{elapsed:.0f} ms after detection]", flush=True)
    elif verbose:
        reason = "voice review is paused" if reviewer.paused else "no action needed"
        print(f"Skipped {command!r}: {reason}.", flush=True)


def listen(args):
    if shutil.which("pw-record") is None:
        raise RuntimeError("Install PipeWire’s pw-record command to use the microphone.")
    recognizer = load_recognizer()
    client = AnkiClient(os.environ.get("ANKI_CONNECT_API_KEY"), verbose=args.verbose)
    reviewer = VoiceReview(client, args.deck)
    capture = ["pw-record", "--raw", "--format", "f32", "--rate", str(SAMPLE_RATE)]
    capture.extend(("--channels", "1", "--latency", "20ms"))
    if args.mic:
        capture.extend(("--target", args.mic))

    with subprocess.Popen([*capture, "-"], stdout=subprocess.PIPE) as recorder:
        try:
            if args.dry_run:
                print("Dry run. Recognized commands will appear here.", flush=True)
            else:
                print(f'Listening for "{args.deck}". Say start review or turn.', flush=True)
            # Decode audio continuously while one command at a time runs in Anki.
            with ThreadPoolExecutor(max_workers=1) as actions:
                pending = None
                for spoken in microphone_commands(
                    recognizer, recorder, args.threshold, verbose=args.verbose
                ):
                    command = SPOKEN_COMMANDS[spoken]
                    if args.verbose or args.dry_run:
                        mapping = f" → {command}" if spoken != command else ""
                        print(f"Heard {spoken!r}{mapping}.", flush=True)
                    if args.dry_run:
                        continue
                    # Pause and resume wait their turn so they always take effect.
                    busy = pending and not pending.done()
                    if busy and command not in ("pause", "resume"):
                        print(
                            "Anki is still processing. Say the command again when it finishes.",
                            flush=True,
                        )
                        continue
                    pending = actions.submit(apply_command, reviewer, command, verbose=args.verbose)
        finally:
            if recorder.poll() is None:
                recorder.terminate()


def main():
    parser = argparse.ArgumentParser(description="Control Anki with offline voice commands.")
    parser.add_argument("--deck", default=PRACTICE_DECK, help="Deck to open and control.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print detections for microphone testing."
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Trace speech estimates and AnkiConnect requests.",
    )
    parser.add_argument("--mic", help="PipeWire input node name or serial.")
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help="Command confidence threshold (0 to 1, default: %(default)s).",
    )
    args = parser.parse_args()
    if not 0 < args.threshold <= 1:
        parser.error("--threshold must be greater than 0 and at most 1")

    try:
        listen(args)
    except KeyboardInterrupt:
        print("\nStopped listening.")
    except (OSError, RuntimeError, ImportError, tarfile.TarError) as error:
        print(f"Anki Voice: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
