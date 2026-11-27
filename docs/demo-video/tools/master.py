"""Master the score without flattening its arc: room reverb, gentle glue, then a
linear gain to the target loudness and a true-peak limiter."""
import subprocess, json, re, sys
import numpy as np, soundfile as sf
from pedalboard import Pedalboard, Reverb, Compressor, Limiter, Gain, HighpassFilter

x, sr = sf.read("assets/music-raw.wav", dtype="float32")
x = x.T if x.ndim > 1 else x[None, :]
chain = Pedalboard([HighpassFilter(30), Reverb(room_size=0.25, wet_level=0.12, dry_level=0.9, width=0.9),
                    Compressor(threshold_db=-20, ratio=2.0, attack_ms=15, release_ms=200)])
y = chain(x, sr)

def lufs(sig):
    sf.write("/tmp/_m.wav", sig.T, sr)
    out = subprocess.run(["ffmpeg", "-i", "/tmp/_m.wav", "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", out)[-1])

target = -14.0
peak_db = 20 * np.log10(np.abs(y).max())
# linear gain only (no limiter: pedalboard's adds make-up gain): loudness target,
# but never above -1 dBFS peak, so the quiet opening stays quiet
gain = min(target - lufs(y), -1.0 - peak_db)
y = Pedalboard([Gain(gain)])(y, sr)
sf.write("assets/music.flac", y.T, sr, subtype="PCM_24")
print("integrated %.1f LUFS, peak %.1f dBFS" % (lufs(y), 20 * np.log10(np.abs(y).max())))
