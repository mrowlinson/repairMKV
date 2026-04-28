# repairMKV

Two related tools for getting damaged Matroska (`.mkv`) files playable again:

1. **`repairMKV.sh`** — a modernised port of [nlopez/repairMKV](https://github.com/nlopez/repairMKV)
   that strips header compression / re-merges files written by old MakeMKV builds
   so they play in stricter players (xbox, PS3, some Smart-TV firmwares, older
   Synology DSMs, etc.). Now works on modern macOS / zsh and current
   `mkvtoolnix`.
2. **`recover/`** — a small toolkit for files whose **EBML / Segment / Tracks
   headers are gone** (zeroed, truncated, or otherwise destroyed) but whose
   Cluster data is still on disk. Walks the surviving clusters, extracts each
   track as a raw codec stream, and — for HEVC/x265 specifically — reconstructs
   the lost VPS/SPS/PPS parameter sets from the encoder settings string
   (typically still present in MediaInfo from a sister file or torrent
   description) so the video can actually be decoded again.

Both pieces are independent. Use whichever matches your damage.

---

## Repository layout

```
repairMKV/
├── repairMKV.sh            # modernised header-compression repair script
├── recover/                # salvage toolkit for catastrophic header damage
│   ├── extract_streams.py  #   walk clusters, dump per-track raw streams
│   ├── encode_donor.sh     #   re-encode a clip with original x265 settings
│   ├── graft_headers.py    #   prepend donor VPS/SPS/PPS to recovered HEVC
│   └── extract_subs.py     #   rebuild a properly timed SRT from clusters
├── README.md
├── LICENSE
└── .gitignore
```

---

## Part 1 — `repairMKV.sh` (modernised)

### What it does

The original repairMKV (2013, by Nico López) was written for a specific bug:
old MakeMKV builds (≤ a particular version) emitted MKV files with header
compression enabled, which broke playback on some hardware decoders. The fix
was to remerge the file with `mkvmerge --compression -1:none` and (on newer
mkvtoolnix) `--engage no_cue_duration,no_cue_relative_position`.

This rewrite preserves the original logic and behaviour but fixes the things
that no longer work on a modern Mac:

| Issue in the original                           | Fix                                             |
|-------------------------------------------------|-------------------------------------------------|
| `date -u -d "$str"` (GNU date)                  | `date -u -j -f` (BSD date) with format fallbacks |
| `[[ $a > $b ]]` for version compare             | `sort -V` based `version_gt` helper             |
| `if [[ $? -eq 0 ]]` after `mkvmerge | tee`      | uses `${pipestatus[1]}` to capture mkvmerge's actual exit |
| Treats `mkvmerge` exit-1 (warnings) as failure  | now treats 0 _and_ 1 as success (1 means warnings, output is fine) |
| `echo -e` (interpreted differently in zsh)      | `print -r --` everywhere                        |
| Args only checked at `$2` (silent drop after)   | proper option-loop, flags can appear in any order |
| Modern mkvinfo output format                    | parsing tightened up; codec-private parsing kept identical |

### Requirements

* zsh 5.x (default macOS shell since Catalina)
* `mkvtoolnix` (`brew install mkvtoolnix`)

### Usage

```sh
./repairMKV.sh <file or folder> [-s] [-f] [-h]

  -s    Simulation mode — don't touch any files, just print what would happen.
  -f    Forced mode — repair the file unconditionally (skip the heuristics).
  -h    Help.
```

Pass a folder and it recursively finds every `.mkv` over 100 MB and processes
each. Logs go to `$TMPDIR/repairMKV.log`.

The script will only repair a file if **all** of these are true (unless `-f`):

* the file has at least one compressed track, **or**
* the file's `Writing application` MKV-header version is newer than the
  baseline (`MKVWORKS=5.8.0`), **and** its mtime is older than the embedded
  Date (i.e. it hasn't already been repaired since being written).

---

## Part 2 — `recover/` (salvage toolkit)

### When to use it

When `mkvinfo` says **`No EBML head found. This file is probably not a
Matroska file.`** but you know it _is_ — typically because:

* the first few MB got zeroed by a bad sector / interrupted write
* a partial download truncated the head (unlikely — heads are at the end of
  download too, but it happens with HTTP-range glitches)
* something corrupted the EBML/Segment/Tracks region while the Cluster data
  (the actual frames) survived intact further into the file

You can confirm by hexdumping: real MKV files start with the four bytes
`1A 45 DF A3` (the EBML magic). If the start is all zeros or random data
instead, the headers are gone but the encoded frames most likely aren't.

### How a Matroska file is laid out (relevant bits)

```
+-------------------------------------------------------------+
| EBML Header        (1A 45 DF A3) — version, doctype         |
| Segment            (18 53 80 67) — wraps everything below   |
|   SeekHead         — index of where stuff is in the segment |
|   Info             — title, duration, TimestampScale        |
|   Tracks           — codec id + CodecPrivate per track      |
|     (CodecPrivate is critical: HEVC VPS/SPS/PPS, EAC3 conf) |
|   Cues             — keyframe → file-offset index           |
|   Cluster ×N       (1F 43 B6 75) — actual encoded frames    |
|     Timecode       — base time of this cluster              |
|     SimpleBlock    — track#, ts-delta, flags, frame data    |
|     BlockGroup     — Block + BlockDuration + ReferenceBlock |
|   Tags / Attachments / Chapters                             |
+-------------------------------------------------------------+
```

The script in this repo assumes that everything **above the first surviving
Cluster** is gone. The Clusters themselves are self-describing once you find
the magic bytes, so the frame data can be recovered. What is _not_ recoverable
from clusters alone is the codec configuration — you have to either guess it
or rebuild it from external information (which is exactly what the HEVC step
below does).

### The recovery workflow

#### 1. Sanity check

```sh
# Is the file actually broken in the way we think?
xxd -l 64 broken.mkv          # all zeros / random instead of '1A 45 DF A3' ?
mkvinfo broken.mkv             # complains 'No EBML head found' ?
```

If the first non-zero byte is far in but you can find the cluster magic
`1F 43 B6 75` somewhere afterwards, the toolkit can probably help.

#### 2. Extract per-track raw streams

```sh
recover/extract_streams.py broken.mkv out_prefix
```

Walks the file from the first cluster, parses each `SimpleBlock` and
`BlockGroup → Block`, splits laced frames according to the lacing flag (Xiph,
fixed-size, or EBML), and writes one `out_prefix.track<N>.bin` per track
number it sees. For HEVC tracks (auto-detected by NAL signature) it converts
the length-prefixed (HVCC) form Matroska uses on disk into Annex-B (start-code)
form so ffmpeg can read the raw stream.

A summary file `out_prefix.summary.txt` lists each track, its frame count,
the first 32 bytes of the first payload, and a guessed codec (`hevc`, `eac3`,
`text`, `unknown`).

#### 3. (HEVC only) Reconstruct VPS / SPS / PPS

This is the hard part. x265 normally writes its parameter sets _only_ into the
Tracks → CodecPrivate slot. If your stream was encoded with `--no-repeat-headers`
(the x265 default), the VPS/SPS/PPS NAL units never appear in-band, so once
CodecPrivate is gone the slices are uninterpretable — every keyframe references
a parameter-set ID that doesn't exist anywhere.

The trick: re-encode a tiny clip with the **exact same** x265 options the
original file used, and steal its VPS/SPS/PPS. Those NAL units are entirely
determined by the parameter values (resolution, profile/tier/level, ref count,
SAO/deblock flags, VUI bits, etc.) — not by the input pixels — so a donor
encode of literally any 8 grey frames produces the right NALs as long as the
options match.

You need the original encoder settings string. MediaInfo extracts it from any
intact sister file, and torrent / release descriptions usually quote it
verbatim. It looks like this:

```
cpuid=1111039 / frame-threads=3 / numa-pools=8 / wpp / no-pmode / ...
ref=4 / no-allow-non-conformance / no-repeat-headers / annexb / no-aud /
no-hrd / ... / ctu=64 / min-cu-size=8 / rect / no-amp / max-tu-size=32 / ...
```

`encode_donor.sh` is a worked example based on the settings used by the file
this toolkit was originally written against. **Edit it for your own file** —
in particular the bitstream-relevant options (everything that ends up in
VPS/SPS/PPS):

* `--profile`, `--high-tier`, `--level-idc`
* `--input-res`, `--fps`, `--input-csp`, `--input-depth`, `--output-depth`
* `--ref`, `--bframes`, `--b-pyramid`, `--open-gop`, `--min-keyint`,
  `--keyint`, `--scenecut`
* `--ctu`, `--min-cu-size`, `--max-tu-size`, `--tu-inter-depth`,
  `--tu-intra-depth`
* `--rect` / `--amp`, `--strong-intra-smoothing`, `--temporal-mvp`,
  `--weightp` / `--weightb`, `--max-merge`, `--limit-refs`
* `--sao`, `--signhide`, `--deblock`
* `--colorprim`, `--transfer`, `--colormatrix`, `--range`, `--chromaloc`
* `--log2-max-poc-lsb`, `--vui-timing-info`, `--vui-hrd-info`, `--no-hrd`
* `--slices`

Most of the remaining options (rate control, AQ, threading, analysis-reuse)
don't change the bitstream-level parameter sets. CLI flag names occasionally
change between x265 versions; if your local x265 rejects an option just remove
it (it's almost certainly the default now).

Then run:

```sh
recover/encode_donor.sh                    # produces donor.hevc
recover/graft_headers.py donor.hevc \      # take VPS/SPS/PPS from donor
                         out_prefix.track1.bin \
                         out_prefix.track1.fixed.hevc
ffprobe out_prefix.track1.fixed.hevc       # should now identify as HEVC
```

#### 4. Rebuild subtitles (if any)

`extract_streams.py` writes raw subtitle payloads back-to-back with no timing
(it doesn't know your TimestampScale). For the SubRip case:

```sh
recover/extract_subs.py broken.mkv out.srt 3   # 3 = subtitle track number
```

Walks clusters again, this time tracking the cluster `Timecode` and each
`Block`'s 16-bit signed delta and the surrounding `BlockGroup`'s
`BlockDuration`. Assumes the default Matroska TimestampScale of 1 ms — true for
~all real-world files; if your file is somehow different you'll need to adjust
the script.

#### 5. Re-mux

```sh
mkvmerge -o repaired.mkv \
  --default-duration 0:24000/1001fps \
  --language 0:eng --track-name 0:"HEVC (recovered)" \
  out_prefix.track1.fixed.hevc \
  --language 0:eng --track-name 0:"E-AC-3 5.1 (recovered)" \
  out_prefix.track2.bin \
  --language 0:eng --track-name 0:"English (recovered)" \
  out.srt
```

Set `--default-duration` to the source frame rate; for typical film content
that's `24000/1001fps` (23.976), TV is `30000/1001fps` (29.97) or `25fps`
(PAL).

### Caveats and limitations

* The **first ~1 GOP of video may be undecodable.** The first NAL after the
  cluster cut is almost always a P-frame referencing pictures we don't have.
  ffmpeg / players will skip frames until they hit the first CRA/IDR keyframe
  and start decoding from there (typically a fraction of a second of black).
* If x265 was built on a platform / version different from your local x265,
  the VPS/SPS/PPS bytes won't be byte-identical — but for the bitstream-level
  parameters that actually matter for decoding, x265 has been stable across
  3.x and 4.x. If you see weird whole-stream artefacts, try a different x265
  version in the donor encode.
* A/V sync is implicit: the audio and video both come out of the cluster
  sequence in order, so they line up at t=0 by construction. If the original
  file had explicit per-track delay metadata, that's gone — but in practice
  this is always zero for normal Matroska files.
* Audio (AC-3, E-AC-3, AAC, FLAC) is much easier than video — these formats
  carry their configuration in every frame, so they "just work" once
  extracted. AAC in raw form (without ADTS) is the one exception; you'd have
  to wrap each frame with an ADTS header before muxing.
* Subtitle reconstruction assumes UTF-8 SubRip (`S_TEXT/UTF8`). PGS, VobSub,
  ASS/SSA all need the lost CodecPrivate (palette, font definitions, header)
  to render correctly — the raw stream survives but is unusable on its own.

### Requirements (recover toolkit)

* Python 3.8+
* `mkvtoolnix` (for the final remux step)
* `ffmpeg` (for verifying the recovered streams)
* `x265` (for the donor encode — `brew install x265`)

---

## Acknowledgements

Original `repairMKV.sh` (2013) by Nico López — <https://github.com/nlopez/repairMKV>.
The clusters-only salvage workflow was developed in 2026 against a real
1.7-hour 1080p10 web-rip whose first 4 MB had been zeroed; both the audio and
video streams (along with the subtitle track) were fully recovered. The
parameter-set transplant idea (encoding a synthetic donor clip with matching
x265 settings) is the only approach that worked when the original CodecPrivate
was unrecoverable.
