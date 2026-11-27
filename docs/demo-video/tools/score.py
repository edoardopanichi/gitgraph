"""Score for the gitgraph launch film, cut to picture.

150 BPM (beat 0.4 s, bar 1.6 s): every scene cut (3.2 s, 20.6 s, 23.8 s) lands on the
eighth-note grid. Hits and effects are placed at the exact second of their picture
event (see brief.md), so some sit off the beat on purpose.

Run:  vs-python tools/score.py && vs-render-midi score.mid -o assets/music.wav --master
"""
import mido

BPM, TPB = 150, 480
BEAT = 60.0 / BPM


def b(sec):  # seconds -> beats
    return sec / BEAT


song = mido.MidiFile(ticks_per_beat=TPB)
song.tracks.append(mido.MidiTrack([mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(BPM))]))


def part(channel, program, notes):
    """notes: (start_beat, length_beats, note, velocity). Channel 9 is drums."""
    track = mido.MidiTrack()
    song.tracks.append(track)
    if channel != 9:
        track.append(mido.Message("program_change", channel=channel, program=program, time=0))
    events = sorted([(int(round(s * TPB)), 1, n, v) for s, l, n, v in notes] +
                    [(int(round((s + l) * TPB)), 0, n, 0) for s, l, n, v in notes], key=lambda e: (e[0], e[1]))
    now = 0
    for tick, on, note, vel in events:
        track.append(mido.Message("note_on" if on else "note_off", channel=channel, note=note, velocity=vel,
                                  time=tick - now))
        now = tick


BAR = 4  # beats
# D minor -> Bb -> F -> C (i-VI-III-VII), the lift of a launch
CHORDS = [[62, 65, 69], [58, 62, 65], [60, 65, 69], [60, 64, 67]]
ROOTS = [38, 34, 41, 36]

pad, bass, keys, arp, drums = [], [], [], [], []

# --- A: hook (0-3.2 s): near silence, the tangled log
pad += [(0, 8, n, 22) for n in CHORDS[0]]
bass += [(0, 8, 26, 26)]
arp += [(b(0.75), 2, 81, 60)]                                   # "untangled." lands

# --- B: terminal (3.2-6.4 s): a pulse starts
for bar in (2, 3):
    c = CHORDS[0] if bar == 2 else CHORDS[1]
    pad += [(bar * BAR, BAR, n, 32 + 8 * (bar - 2)) for n in c]
    bass += [(bar * BAR + e / 2, 0.4, ROOTS[bar - 2], 40 + 10 * (bar - 2) + e) for e in range(8)]
    drums += [(bar * BAR + e / 2, 0.1, 42, 24 + 4 * (e % 2) + 6 * (bar - 2)) for e in range(8)]
drums += [(b(5.4), 1, 49, 92)]                                   # the window opens

# --- C: the product works (6.4-19.2 s): full groove, bars 4-11
for bar in range(4, 12):
    i = (bar - 4) % 4
    c, r = CHORDS[i], ROOTS[i]
    s = bar * BAR
    pad += [(s, BAR, n, 56) for n in c]
    keys += [(s + off, 0.45, n, 64) for off in (0.5, 1.5, 2.5, 3.0) for n in c]      # offbeat stabs
    bass += [(s + e / 2, 0.42, r if e not in (3, 7) else r + 12, 92) for e in range(8)]
    arp += [(s + e / 2, 0.35, c[e % 3] + 12, 52 + (8 if e % 2 == 0 else 0)) for e in range(8)]
    drums += [(s + q, 0.1, 36, 108) for q in range(4)]                                # kick
    drums += [(s + q, 0.1, 39, 82) for q in (1, 3)]                                   # clap
    drums += [(s + e / 2, 0.1, 42, 50 + (10 if e % 2 else 0)) for e in range(8)]      # hats
    drums += [(s + 3.5, 0.3, 46, 58)]                                                 # open hat
drums += [(b(6.4), 1, 49, 100)]

# --- D: riser into the payoff (19.2-20.6 s)
pad += [(48, 3.5, n, 60) for n in CHORDS[3]]
drums += [(48 + k * 0.25, 0.1, 38, int(40 + 60 * k / 13)) for k in range(14)]       # snare roll up
bass += [(48, 3.5, 36, 70)]
song_riser = [(b(19.3), b(20.6) - b(19.3), 60, 90)]                                  # reverse cymbal

# --- E: git/git, 86,446 (20.6-23.8 s)
drums += [(b(20.6), 1, 49, 118), (b(20.6), 0.2, 36, 120)]
pad += [(b(20.6), b(23.8) - b(20.6), n, 60) for n in CHORDS[0]]
bass += [(b(20.6), 1.5, 26, 100)]
for k in range(1, 8):                                                                  # pulse under the count
    t = b(20.6) + k * 1.0
    drums += [(t, 0.1, 36, 96)]
    drums += [(t + 0.5, 0.1, 42, 58)]
    bass += [(t, 0.45, 38, 84)]
drums += [(b(21.4) + k, 0.1, 39, 74) for k in range(0, 6, 2)]

# --- F: the mark (23.8 s) and its ring-out
end = b(23.8)
drums += [(end, 2, 49, 110), (end, 0.2, 36, 118)]
final = [53, 57, 60, 65, 69, 72]                                                        # F major, the resolve
pad += [(end, b(27.3) - end, n, 70) for n in final]
keys += [(end, 3, n, 80) for n in final[1:]]
bass += [(end, b(27.3) - end, 29, 96)]
arp += [(b(23.9) + k * b(0.09), 1.2, n, 86) for k, n in enumerate((77, 81, 84))]      # the three dots

# --- effects on visible actions (one lane)
keys_fx = [(b(3.75 + i * 0.075), 0.08, 86, 44) for i in range(9)] + [(b(4.65), 0.12, 79, 70)]   # typing, Enter
keys_fx += [(b(t), 0.08, 86, 34) for t in (14.05, 14.25, 14.45, 14.65)] + [(b(15.15), 0.12, 79, 52)]
clicks = [(b(t), 0.1, 37, 120) for t in (10.86, 13.8, 17.01)]                          # mouse clicks

part(0, 89, pad)          # warm pad
part(1, 38, bass)         # synth bass 1
part(2, 4, keys)          # electric piano
part(3, 98, arp)          # crystal
part(4, 119, song_riser)  # reverse cymbal
part(5, 115, keys_fx)     # woodblock: key ticks
part(9, 0, drums + clicks)
song.save("score.mid")
print("score.mid: %.1f s" % song.length)
