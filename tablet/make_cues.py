"""Two short cues for the pet. Done resolves; a question rises and stops."""
import math
import struct
import wave
from pathlib import Path

RATE = 22050
OUT = Path(__file__).resolve().parent / "assets"


def env(i, n):
    attack = min(1.0, i / (RATE * 0.012))
    decay = math.exp(-1.25 * i / n)
    release = min(1.0, (n - i - 1) / (RATE * 0.020))
    return attack * decay * release


def tone(freq, ms, gain, harmonic=0.0):
    n = int(RATE * ms / 1000)
    samples = []
    for i in range(n):
        t = i / RATE
        wave_s = math.sin(2 * math.pi * freq * t)
        if harmonic:
            wave_s += harmonic * math.sin(2 * math.pi * freq * 2 * t)
        samples.append(wave_s * gain * env(i, n))
    return samples


def silence(ms):
    return [0.0] * int(RATE * ms / 1000)


def write(name, samples):
    path = OUT / name
    scale = 0.9 / max(map(abs, samples))
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        frames = bytearray()
        for sample in samples:
            frames += struct.pack("<h", int(sample * scale * 32767))
        handle.writeframes(frames)
    print(path.name, path.stat().st_size)


def main():
    # G4 then C5: a small cadence that lands.
    done = []
    done += tone(392.0, 150, 0.34, 0.18)
    done += silence(45)
    done += tone(523.25, 280, 0.30, 0.14)
    write("done.wav", done)
    # E5 then A5: it rises and does not settle.
    ask = []
    ask += tone(659.25, 90, 0.28)
    ask += silence(40)
    ask += tone(880.0, 130, 0.24)
    write("ask.wav", ask)


if __name__ == "__main__":
    main()
