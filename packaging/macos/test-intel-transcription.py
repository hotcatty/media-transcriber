"""Exercise the installed Intel engine with speech made locally by macOS."""
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

assert platform.machine() == "x86_64", platform.machine()
data = Path.home() / "Library/Application Support/media-transcriber"
runtime = data / "mac-runtime-x86_64"
assert Path(sys.prefix).resolve() == runtime.resolve(), sys.prefix
os.environ["MT_FFMPEG"] = str(runtime / "bin/ffmpeg")
os.environ["MT_FFPROBE"] = str(runtime / "bin/ffprobe")
os.environ["MT_MODELS_DIR"] = str(data / "models")
sys.path.insert(0, str(data / "app/backend"))

import audio
import engines
from engines.base import AudioChunk

engine = engines.get_local_engine()
print("Installed engine:", engine.info, flush=True)
assert engine.info.backend == "faster-whisper" and engine.info.device == "CPU"
assert engine.info.model == "small"
with tempfile.TemporaryDirectory(dir=data) as path:
    source = Path(path) / "sample.aiff"
    subprocess.run(["/usr/bin/say", "-o", str(source), "-r", "145",
                    "Hello, this is a test of the microphone. The quick brown fox jumps over the lazy dog."],
                   check=True, timeout=25)
    seconds = audio.probe_duration(source)
    assert seconds > 2, seconds
    result = engine.transcribe_chunk(AudioChunk(0, 0, seconds, source, Path(path)),
                                     language="en", initial_prompt="")
    text = " ".join(s.text for s in result.segments)
    print("Synthetic audio transcript:", text, flush=True)
    words = set(re.findall(r"[a-z]+", text.lower()))
    assert len(words.intersection({"microphone", "quick", "brown", "fox", "lazy", "dog"})) >= 4, text
    assert result.segments[0].start < result.segments[-1].end
    print("PASS Intel CPU inference and timestamps", flush=True)
