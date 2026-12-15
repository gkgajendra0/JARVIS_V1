"""Record the owner reading the benchmark prompts (16 kHz mono WAV + manifest).

Usage: python record_prompts.py --out DIR [--prompts prompts.json] [--device N]

Press Enter to start each prompt, read it naturally (Hinglish as you would say it),
then press Enter to stop. Keep ~0.5 s of silence after speaking. Recordings stay on
this PC; only fictional prompts are used.
"""

from __future__ import annotations

import argparse
import json
import queue
import wave
from pathlib import Path

import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--prompts", type=Path, default=Path(__file__).with_name("prompts.json")
    )
    parser.add_argument("--device", type=int, default=None)
    args = parser.parse_args()

    import sounddevice as sd

    prompts = json.loads(args.prompts.read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for prompt in prompts:
        input(f"\n[{prompt['id']}] Press Enter, then say:  {prompt['text']}")
        chunks: queue.Queue[np.ndarray] = queue.Queue()
        with sd.InputStream(
            samplerate=16_000,
            channels=1,
            dtype="int16",
            device=args.device,
            callback=lambda data, *_, sink=chunks: sink.put(data.copy()),
        ):
            input("   recording... press Enter to stop")
        audio = np.concatenate(list(chunks.queue)) if not chunks.empty() else None
        if audio is None:
            print("   (nothing recorded, skipped)")
            continue
        path = args.out / f"{prompt['id']}.wav"
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16_000)
            handle.writeframes(audio.tobytes())
        manifest.append({**prompt, "audio": path.name})
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nWrote {len(manifest)} recordings to {args.out}")


if __name__ == "__main__":
    main()
