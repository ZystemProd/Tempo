# Tempo

A practice player and song library for musicians. Slow songs down or speed them up without changing the pitch (Rubber Band R3 engine), loop passages, transpose, follow along with synced lyrics, see a lead sheet with the chords of every bar and the sung melody (and save it as PDF or MusicXML), and split songs into instruments.

Works on Windows and Mac.

## Download

Get the newest version from **[Releases](../../releases/latest)**. New versions are currently built for Intel Macs only. For Windows or Apple Silicon, download the app from **[Tempo 1.13.0](../../releases/tag/v1.13.0)** and then click **Updates** in Tempo. If a new version has no Mac file yet, it is still being built: try again a little later.

| File | For |
|---|---|
| `Tempo-Windows.zip` | Windows app. Unzip and run `Tempo.exe`. |
| `Tempo-Mac.zip` | Mac with Apple Silicon (M1, M2, M3, M4…). Unzip, then right-click `Tempo.app` > Open the first time. |
| `Tempo-Mac-Intel.zip` | Mac with an Intel processor. Same steps. |
| `Tempo-source.zip` | Python version for any Windows or Mac computer. See `README.txt` inside. |

Not sure which Mac you have? Apple menu › About This Mac: it says either "Chip: Apple M…" or "Processor: Intel…".

Instrument splitting is an optional add-on: Tempo downloads it (`Tempo-Splitter-*.zip`) the first time you click **Download instrument splitter**.

Tempo checks for new versions itself: click **Updates** in the toolbar.

## Publishing a new version

Add what is new to `WHATS-NEW.md`, in plain words: Tempo shows it in its update window. Then raise `__version__` in `tempo/__init__.py` and push to `main`. GitHub Actions tags the version (`v1.2.3`), builds the app and the splitter add-on for the computers listed under `build` in `packaging/targets.json`, and publishes the release automatically (apps after about 5 minutes, add-on a few minutes later). Tempo's **Updates** button finds it from then on.

Pushes that don't change the version don't publish anything.

To build for more computers again, add `windows` and/or `mac-apple-silicon` to `build` in `packaging/targets.json`. Computers that are left out still get quick updates, as long as Tempo's built-in parts stay the same. A change to `requirements.txt`, `run_tempo.py` or `packaging/build-app.sh` makes the next release a full download, which only the listed computers can install.

## Credits

Time stretching by [Rubber Band Library](https://breakfastquay.com/rubberband/) via `pylibrb`. Lyrics from [LRCLIB](https://lrclib.net). Instrument separation by [Demucs](https://github.com/facebookresearch/demucs). Chord recognition with the model of [Jiang et al., ISMIR 2019](https://github.com/music-x-lab/ISMIR2019-Large-Vocabulary-Chord-Recognition) and [BTC, ISMIR 2019](https://github.com/jayg996/BTC-ISMIR19).
