"""Silent tests. No focused control is read and no model is downloaded."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings
import wave

import neutts
from neutts.neutts_mini import Word
import numpy as np

import reader


def cli(*args, text="A train leaves at ten."):
    return subprocess.run(
        [sys.executable, "-B", str(Path(reader.__file__)), *args],
        input=text.encode("utf-8"),
        capture_output=True,
        timeout=30,
    )


class TextTests(unittest.TestCase):
    def test_blank_selection(self):
        result = cli("--system", text=" \r\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"No text selected", result.stderr)

    def test_plain_text(self):
        with self.assertRaises(ValueError):
            reader.normalize("partial\0selection")
        self.assertEqual(reader.normalize("Niño\n\t  €5"), "Niño €5")

    def test_split_preserves_currency(self):
        text = "Price: $4.50. Can we go? Yes!"
        self.assertEqual(list(reader.phrases(text)), ["Price: $4.50.", "Can we go?", "Yes!"])

    def test_long_text(self):
        text = ("Ask about the nearest station " * 31).strip()
        parts = list(reader.phrases(text))
        self.assertEqual(" ".join(parts), text)
        self.assertTrue(all(0 < len(part) <= 140 for part in parts))

    def test_unspaced_text(self):
        text = "出口在哪里？" + "車" * 122 + "。"
        parts = list(reader.phrases(text))
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(0 < len(part) <= 48 for part in parts))

    @patch.object(reader.sys, "platform", "win32")
    @patch.object(reader.time, "sleep")
    @patch.object(reader.subprocess, "CREATE_NO_WINDOW", 0, create=True)
    @patch.object(reader.subprocess, "run")
    def test_selected_text(self, run, sleep):
        run.return_value = SimpleNamespace(stdout="Vía dos".encode(), returncode=0)
        self.assertEqual(reader.windows_selection(), "Vía dos")
        self.assertIn("IsPassword", run.call_args.args[0][-1])
        run.return_value.returncode = 2
        with self.assertRaises(ValueError):
            reader.windows_selection()

    @patch.object(reader.subprocess, "run")
    def test_text_uses_stdin(self, run):
        text = "$(a command) [[slnc 5000]]"
        with patch.object(reader.sys, "platform", "win32"):
            reader.system_speech(text, None)
        self.assertNotIn(text, str(run.call_args.args))
        self.assertEqual(run.call_args.kwargs["input"], text.encode())
        with patch.object(reader.sys, "platform", "darwin"):
            reader.system_speech(text, Path("file.wav"))
        self.assertNotIn(text, str(run.call_args.args))
        self.assertNotIn(b"[[", run.call_args.kwargs["input"])


class AudioTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.wav = self.root / "speech.wav"
        self.words = self.root / "speech.json"
        self.options = SimpleNamespace(
            models=self.root,
            language="en",
            speaker="amelia",
            wav=self.wav,
            words=self.words,
        )

    @unittest.skipUnless(sys.platform in {"darwin", "win32"}, "Desktop system voice required")
    def test_installed_voice_to_file(self):
        result = cli("--system", "--wav", self.wav)
        self.assertEqual(result.returncode, 0, result.stderr)
        with wave.open(str(self.wav)) as audio:
            self.assertGreater(audio.getnframes(), audio.getframerate() // 4)
            self.assertGreater(len(set(audio.readframes(audio.getnframes()))), 16)

    def test_refuses_to_overwrite(self):
        self.wav.write_bytes(b"preserve")
        self.assertEqual(cli("--system", "--wav", self.wav).returncode, 1)
        self.assertEqual(self.wav.read_bytes(), b"preserve")

    def test_word_option_is_neural_only(self):
        self.assertEqual(cli("--system", "--words", self.words).returncode, 2)
        self.assertEqual(cli("--models", self.root, "--words", self.words).returncode, 2)

    def test_missing_path_never_reaches_hub(self):
        self.options.models = self.root / "absent"
        with patch.object(neutts, "NeuTTSMini") as constructor:
            with self.assertRaises(ValueError):
                reader.run(self.options, "Hello")
            constructor.assert_not_called()

    def test_native_runtime_rejects_empty_directory(self):
        result = cli("--models", self.root, "--wav", self.wav)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"missing model files", result.stderr)
        self.assertFalse(self.wav.exists())

    @patch.object(neutts, "NeuTTSMini", autospec=True)
    def test_timestamp_offsets_and_audio(self, constructor):
        model = constructor.return_value
        model.sample_rate = 24000

        def blocks(text, speaker):
            self.assertEqual(speaker, "amelia")
            yield np.full(12000, 0.1, dtype=np.float32), []
            yield np.full(12000, 0.2, dtype=np.float32), [Word(text, 0.2, 0.8)]
            yield np.empty(0, dtype=np.float32), [Word("halt", 0.8, 1.0)]

        model.infer_stream_with_words.side_effect = blocks
        reader.run(self.options, "First. Second.")
        constructor.assert_called_once_with(
            str(self.root.resolve()), language="en", neural_engine="off", telemetry=False, seed=0
        )
        self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
        model.close.assert_called_once()
        with wave.open(str(self.wav)) as audio:
            self.assertEqual(audio.getnframes(), 48000)
            self.assertEqual(audio.getframerate(), 24000)
        words = json.loads(self.words.read_text())
        self.assertEqual([w["start"] for w in words], [0.2, 0.8, 1.2, 1.8])
        self.assertEqual(words[-1]["end"], 2.0)

    @patch.object(neutts, "NeuTTSMini", autospec=True)
    def test_cut_short_does_not_publish_partial_wav(self, constructor):
        model = constructor.return_value
        model.sample_rate = 24000

        def short(*args, **kwargs):
            yield np.ones(100, dtype=np.float32), []
            warnings.warn("the audio stopped at the 30 s limit before the end of the text")

        model.infer_stream_with_words.side_effect = short
        with self.assertRaises(UserWarning):
            reader.run(self.options, "Long phrase.")
        model.close.assert_called_once()
        self.assertFalse(self.wav.exists())
        self.assertFalse(self.words.exists())

    @patch("sounddevice.OutputStream")
    def test_missing_audio_device(self, output):
        import sounddevice

        output.side_effect = sounddevice.PortAudioError("missing device")
        with self.assertRaisesRegex(RuntimeError, "--wav"):
            with reader.audio_sink(None, 24000):
                self.fail("Expected playback to stop")

    @patch("sounddevice.OutputStream")
    @patch.object(neutts, "NeuTTSMini", autospec=True)
    def test_stream_to_sound_device(self, constructor, output):
        self.options.wav = self.options.words = None
        model = constructor.return_value
        model.sample_rate = 24000
        samples = np.ones(300, dtype=np.float32)
        model.infer_stream_with_words.return_value = [(samples, [])]
        reader.run(self.options, "Hello.")
        output.assert_called_once_with(samplerate=24000, channels=1, dtype="float32")
        output.return_value.__enter__.return_value.write.assert_called_once_with(samples)
        self.assertFalse(self.wav.exists())


if __name__ == "__main__":
    unittest.main()
