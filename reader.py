"""Read a selection aloud or save it to a WAV using only local voices."""

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import warnings
import wave


POWERSHELL = [
    str(
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / r"System32\WindowsPowerShell\v1.0\powershell.exe"
    ),
    "-NoProfile",
    "-NonInteractive",
    "-Command",
]

GET_SELECTION = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
$target = [Windows.Automation.AutomationElement]::FocusedElement
if ($null -eq $target -or $target.Current.IsPassword) { exit 2 }
$pattern = $target.GetCurrentPattern([Windows.Automation.TextPattern]::Pattern)
foreach ($range in $pattern.GetSelection()) { [Console]::WriteLine($range.GetText(-1)) }
"""

WINDOWS_SPEECH = """
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$speaker = [System.Speech.Synthesis.SpeechSynthesizer]::new()
try {
    if ($env:READER_OUTPUT) { $speaker.SetOutputToWaveFile($env:READER_OUTPUT) }
    else { $speaker.SetOutputToDefaultAudioDevice() }
    $speaker.Speak([Console]::In.ReadToEnd())
} finally { $speaker.Dispose() }
"""


def windows_selection():
    if sys.platform != "win32":
        raise ValueError("--selection needs Windows. On macOS pass selected text to stdin.")
    print("Focus the selected text within 4 seconds.", file=sys.stderr)
    time.sleep(4)
    result = subprocess.run(
        [*POWERSHELL, GET_SELECTION],
        capture_output=True,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise ValueError("Selection unavailable. Use a control with UI Automation text support.")
    return result.stdout.decode("utf-8")


def normalize(text):
    if "\x00" in text:
        raise ValueError("Expected plain text.")
    text = " ".join(text.split())
    if not text:
        raise ValueError("No text selected.")
    return text


def phrases(text):
    """Prefer sentence boundaries and avoid splitting prices at decimal points."""
    limit = 48 if re.search(r"[\u3040-\u9fff\uac00-\ud7af]", text) else 140
    for sentence in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", text):
        sentence = sentence.strip()
        while len(sentence) > limit:
            length = sentence.rfind(" ", 0, limit + 1)
            if length < limit // 2:
                length = limit
            yield sentence[:length]
            sentence = sentence[length:].lstrip()
        if sentence:
            yield sentence


def system_speech(text, destination):
    # Only fixed commands go to a shell. The selection travels as UTF-8 on stdin.
    env = os.environ.copy()
    if sys.platform == "win32":
        command = [*POWERSHELL, WINDOWS_SPEECH]
        env["READER_OUTPUT"] = str(destination) if destination else ""
    elif sys.platform == "darwin":
        command = ["/usr/bin/say", "-f", "-"]
        # Do not let selected text enable embedded speech commands.
        text = text.replace("[", "[ ")
        if destination:
            command.extend(["-o", str(destination), "--file-format=WAVE", "--data-format=LEI16@22050"])
    else:
        raise ValueError("System speech requires macOS or Windows. Use --models on Linux.")
    subprocess.run(command, input=text.encode("utf-8"), env=env, check=True)


def stream(model, text, speaker, sink, timings):
    frames = 0
    for phrase in phrases(text):
        start = frames
        for block, words in model.infer_stream_with_words(phrase, speaker=speaker):
            if len(block):
                sink.write(block)
                frames += len(block)
            if timings is not None:
                offset = start / model.sample_rate
                for word in words:
                    timings.append(
                        dict(text=word.text, start=offset + word.start, end=offset + word.end)
                    )
        if frames == start:
            raise RuntimeError("The model produced no speech for a phrase.")


@contextmanager
def audio_sink(destination, sample_rate):
    if destination:
        import soundfile

        with soundfile.SoundFile(destination, "w", sample_rate, 1, subtype="PCM_16") as output:
            yield output
    else:
        import sounddevice

        try:
            with sounddevice.OutputStream(samplerate=sample_rate, channels=1, dtype="float32") as output:
                yield output
        except sounddevice.PortAudioError as exc:
            raise RuntimeError("Check the default audio device or use --wav.") from exc


def neural_speech(text, destination, options, timings):
    directory = options.models.expanduser().resolve()
    if not directory.is_dir():
        raise ValueError("--models must point to an existing local Mini 1 directory.")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["NEUTTS_TELEMETRY"] = "0"
    from neutts import NeuTTSMini

    with closing(
        NeuTTSMini(
            str(directory),
            language=options.language or "en",
            neural_engine="off",
            telemetry=False,
            seed=0,
        )
    ) as model:
        with audio_sink(destination, model.sample_rate) as sink, warnings.catch_warnings():
            warnings.filterwarnings("error", message="the audio stopped at the 30 s limit.*")
            stream(model, text, options.speaker, sink, timings)


def run(options, text):
    text = normalize(text)
    timings = [] if options.words else None

    def render(path):
        if options.models:
            neural_speech(text, path, options, timings)
        else:
            system_speech(text, path)

    if not options.wav:
        render(None)
        return
    if options.wav.suffix.lower() != ".wav":
        raise ValueError("Use a .wav filename.")
    if options.words and options.words.suffix.lower() != ".json":
        raise ValueError("Use a .json filename for word timings.")
    if options.wav.exists() or (options.words and options.words.exists()):
        raise FileExistsError("Choose new output filenames.")
    with tempfile.TemporaryDirectory(dir=options.wav.absolute().parent) as folder:
        path = Path(folder) / "audio.wav"
        render(path)
        with wave.open(str(path)) as audio:
            if not audio.getnframes():
                raise RuntimeError("No audio frames received.")
        with options.wav.open("xb") as target, path.open("rb") as source:
            while block := source.read(65536):
                target.write(block)
    if options.words:
        with options.words.open("x", encoding="utf-8") as target:
            json.dump(timings, target, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    engine = parser.add_mutually_exclusive_group(required=True)
    engine.add_argument("--models", type=Path, help="Local NeuTTS Mini 1 model folder")
    engine.add_argument("--system", action="store_true", help="Installed voice on macOS or Windows")
    parser.add_argument(
        "--selection", action="store_true", help="Read the Windows selection instead of UTF-8 stdin"
    )
    parser.add_argument("--language", help="Mini 1 language code, e.g. en, en-GB, de or ja")
    parser.add_argument("--speaker", help="Mini 1 built-in voice")
    parser.add_argument("--wav", type=Path, help="Save to a new file instead of playing")
    parser.add_argument("--words", type=Path, help="Save Mini 1 word timings to JSON alongside --wav")
    options = parser.parse_args()
    if options.system and (options.language or options.speaker or options.words):
        parser.error("--language, --speaker and --words require --models")
    if options.words and not options.wav:
        parser.error("--words requires --wav")
    try:
        text = windows_selection() if options.selection else sys.stdin.buffer.read().decode("utf-8-sig")
        run(options, text)
    except KeyboardInterrupt:
        return 130
    except (
        OSError,
        ValueError,
        ImportError,
        RuntimeError,
        Warning,
        wave.Error,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(1, f"Reader error: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
