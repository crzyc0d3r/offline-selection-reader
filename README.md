# Offline selection reader

Select a paragraph, press a shortcut and hear it read aloud. The reader takes text
from a macOS Quick Action, a Windows text control or a pipe. It never reads the
clipboard. Use [NeuTTS Mini 1](https://github.com/neuphonic/neutts) for streaming
speech and optional word timings, or try an installed desktop voice right away.

```mermaid
flowchart LR
    A[Mac Quick Action or stdin] --> C[Plain text]
    B[Windows selection] --> C
    C --> D[Short phrases]
    D --> E[Local Mini 1 CPU model]
    C --> F[Installed desktop voice]
    E --> G[Speakers or WAV]
    F --> G
    E -. optional .-> H[Word timings JSON]
```

## First listen

Use Python 3.10+ and a locally installed system voice. This path needs no
packages, model files or accounts. In macOS Terminal, use `python3` for `python`
if needed. Run these commands from this directory.

```sh
echo "A train leaves at ten." | python reader.py --system --wav train.wav
echo "A train leaves at ten." | python reader.py --system
```

The first command writes a WAV without playing it. The second speaks through
the default audio device. Both use macOS `say` or Windows PowerShell 5.1 and
`System.Speech`. Use UTF-8 input, for example from PowerShell 7.

## Set up Mini 1 once

Use Apple silicon with macOS 13+, supported 64-bit Linux, or 64-bit Windows.
Check the [upstream runtime requirements](https://github.com/neuphonic/neutts#choose-a-runtime)
for CPU support. On Linux, speaker output and the test suite also need PortAudio.

1. Run `python -m venv .venv` and activate it with `source .venv/bin/activate`
   on macOS or Linux, or `.\.venv\Scripts\Activate.ps1` in PowerShell.
2. Install the pinned runtime and audio packages with
   `python -m pip install -r requirements.txt`.
3. Review the access conditions on the [Mini 1 model page](https://huggingface.co/neuphonic/neutts-mini-1).
   If you accept, sign in with `hf auth login` using a read token. Keep tokens
   outside this project. Download the CPU weights while connected.

```sh
hf download neuphonic/neutts-mini-1 neutts-backbone-q8_0.gguf neutts-decoder-q8_0.gguf --local-dir models
```

For Japanese, also run `hf download neuphonic/neutts-mini-1 --include "japanese/*" --local-dir models`.
Once the files are local, disconnect and try both modes.

```sh
echo "The next train leaves at ten. Meet me on platform two." | python reader.py --models models
echo "Der Zug kommt um zehn." | python reader.py --models models --language de --speaker lena --wav zug.wav --words zug.json
```

The model loads once per invocation. Audio flows to the device as blocks arrive.
A saved WAV is mono PCM at 24 kHz. Each JSON entry contains `text`, `start` and
`end` in seconds from the beginning of the file. The words reflect pronunciation,
including expanded numbers. Use [a stock voice](https://github.com/neuphonic/neutts/blob/main/neutts/voices/VOICES.md)
that fits the language or omit `--speaker` to use that language's default.

## Use a selection

### macOS

Create an Automator **Quick Action** that receives **text** in **any application**.
Leave **Output replaces selected text** off. Add **Run Shell Script** and pass
input **to stdin**. Adjust the directory below to your checkout.

```sh
cd "$HOME/offline-selection-reader" || exit 1
exec .venv/bin/python reader.py --models models >/dev/null
```

Save as **Read selection**. In System Settings, open Keyboard → Keyboard
Shortcuts → Services and assign a shortcut. Select text in a compatible app
and use the shortcut or the app's Services menu. For the desktop voice,
replace `--models models` with `--system`. A working Python executable is still
required. See [Apple's guide to system services](https://developer.apple.com/library/archive/documentation/LanguagesUtilities/Conceptual/MacAutomationScriptingGuide/MakeaSystem-WideService.html).

### Windows

Run `python reader.py --selection --system` or
`python reader.py --selection --models models`. Switch to the target application
within four seconds and keep the desired text selected. The reader asks the
focused control for its selected ranges once. Password controls are excluded.
Apps without UI Automation TextPattern support can supply plain text by pipe.
For a silent trial, append `--wav selection.wav`.

## Limits and privacy

- This reads selectable text. It does not perform OCR or describe icons.
- The Mini 1 path requires a local directory, disables telemetry and forces
  Hugging Face offline mode before importing the runtime. Missing files cause
  an error. The system path uses the operating system's configured voice.
- The reader normalizes whitespace. It splits long input into short phrases
  to stay within the model's 30-second limit per request. Dense numbers and
  long URLs can still exceed it. Select a smaller passage if the reader stops.
- Output filenames must be new. Keep audio and timing files private because
  they capture what you selected. Playback alone creates neither file.

## Code map

| File | Responsibility |
| --- | --- |
| `README.md` | Explains the audio paths, setup and selection shortcuts. |
| `reader.py` | Reads stdin or the Windows selection, prepares phrases, runs the chosen engine and streams audio or saves a WAV and optional word timings. |
| `test_reader.py` | Exercises text handling, Windows selection with a test double, offline model loading, timing offsets, file safety and real desktop WAV generation. |
| `requirements.txt` | Installs Mini 1, file audio and playback dependencies for neural speech and tests. |
| `.gitignore` | Excludes environments, data, downloads, speech files and transcripts. |

## Verify

After installing the requirements, run `python -B -m unittest -v`. Tests are
silent. They load the actual Mini runtime against an empty model directory,
simulate the speech blocks and the audio device, and render a real WAV on
Windows or macOS using the installed voice. To check Mini synthesis itself,
run the German example above with the downloaded weights and inspect the resulting
audio and timings.
