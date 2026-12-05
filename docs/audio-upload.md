# Uploading playback WAV recordings to RB-Cloud

Status (2026-12-05): implemented in `rb_cloud_sync.py` (OTA version 4) and in rb-cloud-php (`upload_audio.php`, `latest_file.php`, `list_audio.php`, `audio_file.php`, `delete_audio.php`). The uploader calls the script names (`latest_file.php`, `upload_audio.php`), not the `/latest/…` rewrite routes. CLAUDE.md "Sync protocol" steps 5–10 are the authoritative description of what the uploader does; this page keeps the design rationale and measurements.

## What is recorded

All recordings go to `/opt/stratux/www/playback`. On an RB image that folder is a symlink to dedicated USB storage, never the boot partition.

| Prefix | Written by | Name | Format | Median / max size |
|---|---|---|---|---|
| `vrin` | rbvoice: what the pilot said to it | `vrin_YYYYMMDDHHMMSS.wav` | 16 kHz, 16-bit, mono | 119 KiB / 633 KiB |
| `vrout` | rbvoice: its spoken answer | `vrout_YYYYMMDDHHMMSS.wav` | 22.5 kHz, 16-bit, mono | 60 KiB / 366 KiB |
| `radio` | rb-sdr-radio: one file per transmission | `radio_YYYYMMDD_HHMMSS_<hertz>.wav` | 16 kHz, 16-bit, mono | 98 KiB / 469 KiB |

Sizes come from the 3,942 recordings in `roastbeef/test-data` (Oct–Nov 2026). A flight produced 11 to 37 MiB of WAV files (81 to 251 files).

## Assumptions

1. **The clock is right.** A recording is useful only together with its flight log, and the flight log needs a GPS fix, which also sets the clock. Files named before the clock was set are out of scope: rbvoice names them `20260413…` on every boot, they sort below anything already uploaded, so they are never sent, except on a device's first upload, when the server holds nothing and every file is sent. They then sit in the cloud dated 2026-04-13, matching no flight. That is accepted.
2. **A file is complete when the uploader sees it.** The files are small and written in one go. rb-sdr-radio writes into `.incomplete/` and renames the finished file into the folder. rbvoice writes each WAV in one call after the utterance ends. So there is no size comparison and no re-sending: a file is either on the server or not.

Filename times are **UTC**. rb-sdr-radio formats them from `datetime.now(tz=UTC)`, and rbvoice uses local time on a Pi set to UTC. On 2026-11-28, `flightlog-20261128142220.0165.sqlite` covers GPS time 14:22:20 to 14:55:48 UTC, and its recordings run from `vrin_20261128142233.wav` to `vrout_20261128145704.wav`. A recording belongs to the flight whose time span contains its time.

## How it works

The uploader runs every 300 s already (`rb_cloud_sync.sh`). After the flight-log pass, the audio pass runs once per prefix (`vrin`, `vrout`, `radio`):

1. `GET /api/latest/{deviceId}?filetype=audio&prefix=<p>` returns the newest file the server holds for that prefix, or `null` for a device that has never uploaded.
2. Pick the local files `<p>_*.wav` whose name sorts after that file (compare the part after `<p>_`, as the server does). Skip 0-byte files: the test data holds 10 of them, left by power cuts.
3. Pack every picked file, for all prefixes, into one ZIP (deflate, level 6), oldest first. If it would pass the server limit, split it into several ZIPs, each under 40 MiB. The server accepts 50 MiB.
4. POST each ZIP to the audio upload endpoint. The server checks every name against the same pattern and writes the files to `storage/<deviceId>/audio/`.

Nothing is kept on the device to remember what was sent: the server's newest file is the only state. A failed upload is simply retried on the next cycle. A file the server rejects that is the newest of its prefix is sent again every cycle, until a newer recording of that prefix is uploaded. That costs bandwidth but loses nothing.

## Deleting recordings

- **In the aircraft:** the user deletes recordings from the RB-01 settings page (Storage tab). That does not affect the uploader: a file deleted before it was sent is just never sent.
- **On the cloud:** the user deletes a recording with the trash icon in the website's audio table. As with flight logs, the server moves it to `storage/<deviceId>/audio/deleted/` rather than erasing it, and `/latest` keeps counting deleted recordings. Otherwise deleting the newest recording would make the aircraft send it again on the next cycle.

**One rule for the server:** it must write a ZIP's files oldest first, and stop at the first failure. If it wrote a newer file and then failed on an older one, `/latest` would report the newer file and the older one would never be sent.

## Should the files be compressed?

Measured on the real recordings (`zlib`, the same deflate as Python's `zipfile`):

| Prefix | Deflate (ZIP) | FLAC level 8 |
|---|---|---|
| `vrin` | 67 % of the original | 48 % |
| `vrout` | 90 % | 71 % |
| `radio` | 91 % | 50–59 % |
| **A whole flight** | **68–76 %** (37.1 → 26.0 MiB on 2026-11-28) | **49–52 %** (37.1 → 18 MiB) |

- Putting a whole flight in one ZIP compresses no better than zipping each file alone. The ZIP is still worth it, as the way to send ~250 files in one request.
- Deflate level 9 gains nothing over level 6 (66.9 % against 67.0 % on `vrin`).
- `vrin` compresses well because the gated input is quiet (RMS around 150), so the top bits of most samples are zero. Radio audio is near full scale and barely compresses with deflate.
- Zipping one flight took about 2 s on a desktop PC. It has not been timed on the Pi 5.

**Decision: ZIP with deflate.** It saves a quarter to a third of the upload, the uploader and `upload_and_extract.php` already use the same code, and the server stores the original WAV, so the website can play it as it is.

**FLAC, if the link is the limit** (for example on LTE): it saves about another 20 % of the original size, but needs an encoder on the device (`flac` or `ffmpeg`) and changes what the server stores. Browsers play FLAC, but `/latest` and the website's file handling would need a `.flac` extension.

## Work to do

**rb-cloud-php**
- Add `radio` to the audio prefixes in `api/latest_file.php`. `radio_20261128_145603_118030000.wav` already fits its name pattern (prefix, `_`, 8 digits, anything, `.wav`).
- A new audio upload endpoint, modelled on `upload_and_extract.php`. It accepts only `.wav` files with a valid name and size, writes them oldest first into `storage/<deviceId>/audio/`, and refuses DEMO.
- `DELETE` for one recording (moves it to `audio/deleted/`), a list of recordings for a time span with deleted ones hidden, and a download that streams one WAV with the same `Authorization` query parameter, so an `<audio>` element can play it.
- `/latest` for audio also looks in `audio/deleted/`, as it does for flight logs.
- Document all of it in `docs/API.md`, and drop that file's warnings about the device clock and the file size for audio, since assumptions 1 and 2 replace them.

**rb-cloud-upload**
- The audio pass described above, with the playback folder as a new config key (default `/opt/stratux/www/playback`).
- Report the audio upload in the stats it already POSTs to `/setEMS`.

**rb-cloud (website)**
- On each flight, a table of its recordings: time, source (`vrin` pilot, `vrout` RB voice, `radio` with its frequency), length, and play and trash buttons.
- Playback synchronised with the chart replay: playing a recording moves the replay to its time, and a running replay plays each recording when its time comes.

## Decisions

- 2026-12-04: `vrout` is uploaded too.
- 2026-12-04: users delete recordings in the aircraft from the settings page, and on the cloud with the trash icon.
