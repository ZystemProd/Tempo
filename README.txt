TEMPO - practice player and song library
=========================================

Slow songs down or speed them up without changing the pitch, loop passages,
transpose, and organise your songs into
collections (per student, book, exam, concert...). Split a song into
instruments (vocals, drums, bass, piano...) and mute or solo any of them.

Speed changes use the Rubber Band R3 engine, the same library professional
audio software uses. At 100% speed the audio plays untouched.


INSTALL ON WINDOWS
------------------
1. Unzip the folder somewhere permanent, e.g. Documents\Tempo.
2. Double-click "Install Tempo (Windows).bat".
   - If Python is missing, a download page opens. Install Python 3.13 and
     tick "Add python.exe to PATH". Then run the installer again.
   - If Windows shows "Windows protected your PC", click "More info" and then
     "Run anyway".
3. Start Tempo with "Start Tempo (Windows).bat".
   Tip: right-click it > Send to > Desktop (create shortcut).


INSTALL ON MAC
--------------
1. Unzip the folder somewhere permanent, e.g. Documents/Tempo.
2. Right-click "Install Tempo (Mac).command" and choose Open, then Open again.
   (Right-click is needed the first time because the file came from the internet.)
   - If Python is missing, a download page opens. Install Python 3.13, then
     run the installer again.
3. Start Tempo with "Start Tempo (Mac).command" (right-click > Open the first time).

The installer prints "Studio engine (Rubber Band R3): ready" at the end. If it
says "not available", Tempo still works with its built-in engine (the same one
as the web version).


USING TEMPO
-----------
Library
  - "Add songs..." / "Add folder..." or drag files and folders onto the window.
    Songs stay where they are on your computer; Tempo only remembers them.
  - Left side: All songs, Favorites, Recently played, and your collections.
    Make a collection with "+ New collection", then drag songs onto it.
  - Click the star to mark a favourite. Right-click a song for details
    (BPM, key, tags), collections, ordering and removing.
  - Search looks in title, artist, album, tags and key.

Player (double-click a song)
  - Speed 25-200% with the slider or the presets. Enter the song's BPM under
    details to see the resulting tempo.
  - Pitch: transpose in semitones; "Fine tune" (cents) matches a recording to
    a piano that isn't at A440.
  - Tempo finds each song's BPM, beats and key by itself (in the background,
    a few seconds per song). They appear in the BPM and Key columns; you can
    correct them under Edit details. If the tempo is shown at half or double
    speed, type the right BPM there and the click follows.
  - Click: a metronome click on every beat of the song. It follows the
    beats Tempo found in the recording, so it stays in time at any speed and
    follows a song that speeds up or slows down a little. Very free tempo
    (strong rubato) can throw it off.
  - Count-in: one bar of clicks before the music starts, either only when you
    press play or also before every loop repeat.
  - Sections: coloured markers above the waveform (Intro, Verse, Chorus,
    Bridge, ...). Once a song has a lead sheet they are worked out from the
    sound, the chords and the timed lyrics together. Before that they come
    from the timed lyrics alone (words that come back = chorus). For other
    songs click "Find sections" in the strip: Tempo listens to the music and
    marks the parts as A, B, C (parts that sound alike share a letter).
    Click a section to play from it, double-click to loop it, drag a marker
    to move it, right-click to rename, delete or add markers, or to go back
    to the automatic sections. Your changes are saved and synced.
    Page Up / Page Down jump to the previous / next section.
  - Zoom: pinch over the waveform, hold Ctrl (Cmd on a Mac) and scroll, or use
    the small + and - buttons. The closest shows 8 seconds. Scroll sideways,
    or drag in the small strip with the whole song, to look at another part.
    While the song plays, the view follows it. The button with the arrow
    shows the whole song again. Drag an edge of the frame in the strip to show
    more or less of the song. Songs with a lead sheet also show the bar lines
    and their numbers.
  - Loop: Set A / Set B, or drag across the waveform.
  - Each song opens at 100% speed, original pitch and no loop.
  - Change the sound output on your computer (headphones, speakers, Bluetooth)
    and Tempo asks if it should switch too. If the output it was using is
    disconnected, it pauses and moves to the new one by itself.
  - "Lead sheet" opens a window with the bars and chords of every section,
    following the music. The first time it listens to the song for about a
    minute, and shows the sheet being made: grey chords are a first guess.
    Without timed lyrics it finds and names the sections (Verse 1,
    Chorus, ...) from the sound; some names and borders will be wrong.
    Click a bar to play from it, double-click to change its chords,
    right-click to rename or move sections. If the bars are wrong, change
    "Beats per bar" or move the bar lines at the top. Chords follow "Pitch".
    "Redo..." listens to the song again and makes a new sheet, for example
    after you have split the song into instruments. You choose whether to keep
    your corrections. If you start over they are put aside, and "Redo..." can
    bring them back.
    A small grey "?" after a chord means that Tempo is not sure of it: check
    those by ear first. In the songs it was tested on almost half of them were
    wrong, and about half of all wrong chords had one. It is about the chord
    itself, not its 7th or bass note. It goes away when you change the chords
    of the bar, and it is not in the PDF or MusicXML file.
    It looks like a printed lead sheet. Once a song is split into instruments,
    Tempo also writes out the sung melody. Expect some wrong notes: about
    8 of 10 were right in the song it was tested on. Right-click a bar and
    choose "Change melody..." to correct it; "Melody" turns the notes off. Low
    voices are written an octave higher than they sound. Bars where nobody
    sings, and songs that are not split, have a slash on every beat. Songs with timed lyrics have
    the words under the bars ("Lyrics" turns them off). With the melody shown,
    each syllable stands under the note it is sung on; about 8 of 10 were right
    in the song it was tested on. Without it only the start of each line is
    known, so a word can end up in the bar beside its own. "Export" saves the sheet as a
    PDF on A4 pages, to print it or give it to a student, or as MusicXML.
    MusicXML is for MuseScore, Sibelius, Dorico or Finale, to change it there:
    the bars, chords, notes, sections and words as you see them, with repeat
    signs when "Compact" is on. Bars with slashes make no sound. MuseScore
    shows D.S. and Coda but plays straight past them, unless you turn on its
    import setting that infers the type of text before you open the file.
    Rows with many words get fewer and wider bars.
    "Compact" writes bars that come back only once, with repeat signs, 1st and
    2nd endings and, when it saves enough, D.C. or D.S. al Coda or al Fine.
    "x4" means that the repeat is played four times, no number means twice. A small note such as "2nd: G7" shows a detail that differs
    one of the times. Changing a chord there changes it every time it is played,
    unless you untick that.
  - "Export..." saves the song as MP3/WAV/M4A/FLAC with your current
    speed, pitch and instrument mix (muted / solo / volume of separated
    parts), for the whole song or just the loop. Handy for students.

Lyrics (sidebar on the right, toggle with the "Lyrics" button)
  - Opening a song looks up its lyrics automatically by title and artist,
    from LRCLIB (lrclib.net), a free and open lyrics database. Needs internet;
    found lyrics are kept, so a song is only looked up once.
  - Many songs have timed lyrics: the current line is highlighted and the
    sidebar scrolls along, also at slower speeds. Click a line to jump there.
  - Out of step? Timed lyrics are made for one particular recording, so a
    different version (longer intro, radio edit, live) can be off. Use
    "Earlier" / "Later" (a quarter second per click), or click "Sync" and then
    the line that is being sung right now. The timing is saved per song.
  - Wrong song or nothing found? Edit the search box (e.g. add the artist),
    pick another version from the list, or use "Paste lyrics..." to add your own.

Keyboard: Space play/pause, Enter back to the start, Left/Right 5 s, [ and ] speed -/+5%,
A and B set loop points, L loop on/off, Ctrl/Cmd+F search.


SPLITTING INSTRUMENTS (optional add-on)
---------------------------------------
Open a song and click "Download instrument splitter" in the Instruments panel
(one-time download, about 200-300 MB; the Python version installs it into
Tempo's own environment). Then click "Split into instruments". "4 parts" gives vocals, drums, bass, other. "6 parts" adds
piano and guitar (piano separation is the least clean of the six).
It takes a few minutes per song on a normal computer; the very first time it
also downloads the separation model (about 80-160 MB). The result is saved, so
each song is only split once.
The instruments are saved as Opus files, about 15-25 MB per song instead of
150 MB or more as WAV. Songs split with Tempo 1.8 or older still use WAV:
the Instruments panel offers "Make all separated instruments smaller" to
convert them. A song starts playing straight away; its separated instruments
are switched in a moment later, once they are read.
Windows with an NVIDIA graphics card: splitting gets much faster with the CUDA
version of PyTorch. Get the pip command from pytorch.org and run it with
.venv\Scripts\python.exe -m pip ...


SYNC BETWEEN COMPUTERS
----------------------
Keep the same library on several computers (Windows and Mac can be mixed):
1. Install Google Drive for desktop (or Dropbox, iCloud Drive, OneDrive).
   Google Drive: in its settings choose "Mirror files", or make the Tempo
   Library folder available offline, so songs open instantly.
2. In Tempo click "Sync" > "Choose sync folder..." and pick a folder in
   your Drive, for example "My Drive". Tempo creates "Tempo Library" there
   and copies your songs into it (your original files are not changed).
3. On the other computer, click "Sync" and choose the same folder. Both
   libraries are combined.
Synced: songs, collections, favourites, song details (BPM, key, tags),
lyrics and their timing, separated instruments, and the BPM/key analysis.
Not synced (per computer): window layout, volume, Click/Count-in settings.
Songs you add while sync is on are copied into the sync folder automatically.
You can also drop audio files straight into "Tempo Library/Songs" with
Explorer or Finder (sub-folders are fine): Tempo adds them within about
10 seconds. Songs you remove from the library stay in that folder and are
not added again unless you add them yourself.
Changes from other computers appear within about 10 seconds. If the same
song is changed on two computers at once, both changes are kept. If both
changed the same thing, such as the lyrics, the latest is kept.

WHERE YOUR DATA IS
------------------
Without sync, the library and separated instruments are in:
  Windows: %APPDATA%\Tempo\Tempo
  Mac:     ~/Library/Application Support/Tempo/Tempo
Back up that folder to keep your library. Your song files are never changed.

UPDATING
  Click "Updates" in Tempo's toolbar (it also checks once a day and shows
  "Update available"). Most updates are quick: only Tempo's own code is
  downloaded (a few hundred KB) and Tempo restarts by itself in seconds.
  When a version changes Tempo's built-in parts, the whole app is downloaded
  instead; Tempo then replaces itself and restarts. Your library is kept.
  New versions are published at https://github.com/ZystemProd/Tempo/releases

PROBLEMS
  Errors are written to tempo-log.txt in the Tempo folder.
