# gitgraph demo video (source)

Source of `docs/demo.mp4` (with music) and `docs/demo.gif` (silent, in the main README).
Built with [HyperFrames](https://hyperframes.heygen.com) (HTML + GSAP rendered to video).
Every UI shot is a real gitgraph screenshot; nothing is mocked up.

| Path | What |
| --- | --- |
| `brief.md` | concept, palette, shot list with times |
| `index.html` | root composition: 4 scenes + the music track |
| `compositions/` | `hook` (tangled git log), `demo` (terminal -> app, hover, click, search, theme), `scale` (git/git counter), `end` (logo) |
| `assets/ui/` | real gitgraph screenshots (1440x810 @2x) of a demo repo, plus git/git |
| `assets/gitlog.*` | real `git log --graph --oneline` of the demo repo (hook background) |
| `tools/score.py` | the music, written to the cut (150 BPM, MIDI) |
| `tools/master.py` | mastering that keeps the quiet-to-loud arc (-14 LUFS, -1 dBFS) |
| `assets/music.flac` | the mastered music |
| `capture/` | how the screenshots were made (demo repo + browser steps) |

## Rebuild

Needs the HyperFrames CLI (`npx hyperframes`), ffmpeg, and for the music Python with `mido`,
`soundfile`, `pedalboard` plus a MIDI renderer with a General MIDI SoundFont (made here with
the VideoStudio toolchain: `vs-python`, `vs-render-midi`).

1. **Screenshots** (only when the UI changed):
   ```sh
   bash capture/make-demo-repo.sh /tmp/weather-app        # the fictional demo repository
   gitgraph /tmp/weather-app --no-open --no-avatars       # prints the URL
   node tests/e2e/cdp.mjs "<chrome>" "<url>" capture/states-1-hover-details.json docs/demo-video/assets/ui
   node tests/e2e/cdp.mjs "<chrome>" "<url>" capture/states-2-search-theme.json docs/demo-video/assets/ui
   # git/git for the scale shot:
   git clone --filter=blob:none --no-checkout https://github.com/git/git /tmp/git
   gitgraph /tmp/git --no-open --no-avatars
   node tests/e2e/cdp.mjs "<chrome>" "<url>" capture/states-3-gitgit.json docs/demo-video/assets/ui
   ```
   (`cdp.mjs` lives in `tests/e2e/`; run from the repo root. Node >= 22, or 20 with
   `--experimental-websocket`.) If positions in the UI move, update the coordinates in
   `compositions/demo.html` (the cursor targets); the first capture prints them (`pos`).
2. **Music** (only when the timing changed):
   ```sh
   vs-python tools/score.py                               # -> score.mid
   vs-render-midi score.mid -o assets/music-raw.wav        # no --master: it flattens the arc
   vs-python tools/master.py                              # -> assets/music.flac
   ```
3. **Video and GIF:**
   ```sh
   npx hyperframes check
   npx hyperframes render -o out/demo.mp4
   cp out/demo.mp4 ../demo.mp4
   ffmpeg -i out/demo.mp4 -vf "fps=12,scale=880:-1:flags=lanczos,palettegen=max_colors=128:stats_mode=diff" pal.png
   ffmpeg -i out/demo.mp4 -i pal.png -lavfi "fps=12,scale=880:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle" ../demo.gif
   ```
   Keep the GIF under ~8 MB (it is about 7 MB at these settings).
