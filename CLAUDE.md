# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A cloud-upload agent for the RB-01 device (a Stratux-based Raspberry Pi). A single Python script, [python/rb_cloud_sync.py](python/rb_cloud_sync.py), periodically zips the SQLite log databases found on the device and uploads them to a remote PHP endpoint, then uploads new playback WAV recordings (see [docs/audio-upload.md](docs/audio-upload.md)). Everything else in `python/` is deployment glue (systemd unit, wrapper loop script, Makefile, config template, OTA version file).

There are no unit tests, no linter config and no `requirements.txt`. The only third‑party dependency is `requests`. The end-to-end test lives in a project skill (below).

## Project skills

- [`e2e-test`](.claude/skills/e2e-test/SKILL.md): runs the real script against a stdlib mock of the RB-Cloud API and `/setEMS` (`python3 .claude/skills/e2e-test/e2e_test.py`). Run it after every change to `rb_cloud_sync.py`; extend it (and the mock) with every behaviour change.
- [`release`](.claude/skills/release/SKILL.md): version bump, `make install`, OTA package, publishing.

Related repos are siblings of this one: `../rb-cloud-php` (the server; its `docs/API.md` and `api/lib/audio.php` are the contract), `../rb-cloud` (website), `../rbvoice` and `../rb-sdr-radio` (write the WAVs), `../roastbeef/test-data` (real flight logs and recordings).

## Commands

Run locally against any folder of `*.sqlite` / `*.sqlite3` files (always use `-v`; without it the script prints only summaries and errors):

```bash
pip install requests
cd python
python3 rb_cloud_sync.py -c rb-cloud.json -s <folder-with-sqlite> -t <temp-folder> -v
# keep the generated ZIPs for inspection
python3 rb_cloud_sync.py -c rb-cloud.json -s ./logs -t ./tmp -v --keep-temp
# point the audio pass at a local folder of *.wav recordings
python3 rb_cloud_sync.py -c rb-cloud.json -s ./logs -t ./tmp -p ./playback -v
```

`-a/--authorization`, `-d/--device-id`, `-u/--url`, `-s/--source`, `-t/--temp`, `-p/--playback`, `-e/--ems-url` override the corresponding keys (`authorization`, `device_id`, `base_url`, `source_folder`, `temp_folder`, `playback_folder`, `ems_url`) in the JSON config. Precedence is flag > config > default. Defaults: `source_folder` `/var/log`, `temp_folder` `/tmp`, `playback_folder` `/opt/stratux/www/playback`, `ems_url` `http://localhost/setEMS` (an explicit `""` disables the stats POST). The service passes only `-c`, so the folders and EMS URL come from the device's config.

Install on the device (needs root; targets `/opt/stratux`, overridable via `STRATUX_HOME`):

```bash
cd python && sudo make install
```

`make install` deliberately does **not** overwrite an existing `www/settings/rb-cloud.json` (`test -f … ||`), so re-installing keeps the device's credentials.

## How it runs on the device

`rb_cloud_sync.service` (runs as user `pi`, `Restart=always`, `StandardOutput=null`) → `rb_cloud_sync.sh` (infinite loop, sleeps 300 s) → `python rb_cloud_sync.py -c /boot/firmware/rb/rb-cloud.json`.

Two things that are easy to get wrong:

- **Config path mismatch is intentional.** The Makefile installs the template to `$(STRATUX_HOME)/www/settings/rb-cloud.json`, but the service reads the live config from `/boot/firmware/rb/rb-cloud.json` (the boot partition, user‑editable from a PC). Don't "fix" one to match the other without checking with the maintainer.
- **Service stdout is discarded**, so there are no logs from the running service. To debug, stop the service and run the script by hand with `-v`.

## Sync protocol (server contract)

All server calls go to `base_url` from the config. **Authorization is sent as a query‑string parameter `Authorization`**, not as an HTTP header, alongside `deviceId`.

1. `GET {base_url}/list_files.php?deviceId=…&Authorization=…` → JSON **array** of `{name|path, size, modified}`. Keyed by basename.
2. For each local file: upload if it is **not on the server** or **local size > remote size**. Comparison is size‑only (the databases are append‑only logs), and remote `size` is the size of the *extracted* `.sqlite`, not the zip.
3. Zip to `{temp}/{stem}.zip`. The zip name is deliberately stable (no timestamp) so each database maps to exactly one file on the server.
4. `POST {base_url}/upload_and_extract.php` multipart with field `file` (+ form field `deviceId`, same query params). Expects JSON `{success, message, files_extracted}` or `{success: false, error}`.
5. **Audio pass** (after the flight logs). For each prefix `vrin`, `vrout`, `radio`: `GET {base_url}/latest_file.php?deviceId=…&filetype=audio&prefix=<p>&Authorization=…` → `{file: name|null, size, modified, deleted}`. On any error the prefix is skipped this cycle (never treated as `null`, which would re-send everything).
6. Pick local `<p>_*.wav` in `playback_folder` (non-recursive, so `.incomplete/` is ignored; 0-byte files skipped; names the server would reject are skipped too: `AUDIO_NAME_PATTERN` plus a real calendar date, the same rule as rb-cloud-php `api/lib/audio.php`) whose name after `<p>_` sorts strictly after the server file's (string compare), or all if `null`. No size comparison: a visible file is complete. A missing playback folder just skips audio.
7. Sort all picked files oldest first (first 14 digits after the prefix's `_`; `radio_YYYYMMDD_HHMMSS_<hz>.wav`, `<p>_YYYYMMDDHHMMSS.wav`) and pack into `{temp}/audio_<n>.zip` (deflate level 6, stored by basename), each under 40 MiB by uncompressed size. A single file over the limit is logged and skipped.
8. `POST {base_url}/upload_audio.php` each ZIP in order, same multipart/params as step 4. Expects `{success: true, written: [...], skipped: [...], rejected: [{file, reason}]}`. `skipped` = already on the server (live or deleted); `rejected` = bad entry (invalid name, empty, too large, not a WAV), logged with `force=True` but not a failure — the server carries on with the batch. An I/O failure is HTTP 500 `{success: false, error, written, skipped, rejected}` listing what it wrote before stopping; those `written` still count. Audio uploaded count = sum of `len(written)`. The local name filter keeps badly named files from reaching the server; a file rejected for its content (empty, too large, not a WAV) that is the newest of its prefix is still re-sent every cycle until a newer one of that prefix is uploaded (harmless, `/latest` never passes it). **Stop at the first failed ZIP**: later ZIPs are newer, and sending them would move the server's latest past the failed files forever.
9. After the run, `POST {ems_url}` (default `http://localhost/setEMS`; skipped if `ems_url` is `""`) with `{"clouduploaded": <uploaded count>, "cloudaudiouploaded": <audio written count>}` — this is the Stratux local web API, used to surface the upload counts in the device UI.
10. Exit code is 1 if any flight-log or audio upload failed (or an audio `latest_file.php` query failed), else 0.

**Audio state lives only on the server.** Nothing is stored on the device about what was sent: the server's newest file per prefix is the only record, so a failed upload is simply retried next cycle. Owner decisions: the device clock is trusted, filename times are UTC.

Network/JSON errors are logged (with `force=True`) and treated as "no remote files" / "upload failed" rather than raising; the loop in `rb_cloud_sync.sh` will simply retry in 5 minutes.

## OTA versioning

`python/ota/cloud.version` holds a single integer (currently `4`, no trailing newline). Bump it once per release that the OTA mechanism should pick up. `python/ota/create_ota_package.sh` builds `cloud-<version>-<date>.tgz` on the device from the *installed* files. Known issue: the Makefile still copies `cloud.version` from `python/`, where it no longer is. See the `release` skill.
