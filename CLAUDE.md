# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A cloud-upload agent for the RB-01 device (a Stratux-based Raspberry Pi). A single Python script, [python/rb_cloud_sync.py](python/rb_cloud_sync.py), periodically zips the SQLite log databases found on the device and uploads them to a remote PHP endpoint. Everything else in `python/` is deployment glue (systemd unit, wrapper loop script, Makefile, config template, OTA version file).

There are no tests, no linter config and no `requirements.txt`. The only third‑party dependency is `requests`.

## Commands

Run locally against any folder of `*.sqlite` / `*.sqlite3` files (always use `-v`; without it the script prints only summaries and errors):

```bash
pip install requests
cd python
python3 rb_cloud_sync.py -c rb-cloud.json -s <folder-with-sqlite> -t <temp-folder> -v
# keep the generated ZIPs for inspection
python3 rb_cloud_sync.py -c rb-cloud.json -s ./logs -t ./tmp -v --keep-temp
```

`-a/--authorization`, `-d/--device-id`, `-u/--url` override the corresponding keys in the JSON config.

Install on the device (needs root; targets `/opt/stratux`, overridable via `STRATUX_HOME`):

```bash
cd python && sudo make install
```

`make install` deliberately does **not** overwrite an existing `www/settings/rb-cloud.json` (`test -f … ||`), so re-installing keeps the device's credentials.

## How it runs on the device

`rb_cloud_sync.service` (runs as user `pi`, `Restart=always`, `StandardOutput=null`) → `rb_cloud_sync.sh` (infinite loop, sleeps 300 s) → `python rb_cloud_sync.py -s /var/log -t /tmp -c /boot/firmware/rb/rb-cloud.json`.

Two things that are easy to get wrong:

- **Config path mismatch is intentional.** The Makefile installs the template to `$(STRATUX_HOME)/www/settings/rb-cloud.json`, but the service reads the live config from `/boot/firmware/rb/rb-cloud.json` (the boot partition, user‑editable from a PC). Don't "fix" one to match the other without checking with the maintainer.
- **Service stdout is discarded**, so there are no logs from the running service. To debug, stop the service and run the script by hand with `-v`.

## Sync protocol (server contract)

All server calls go to `base_url` from the config. **Authorization is sent as a query‑string parameter `Authorization`**, not as an HTTP header, alongside `deviceId`.

1. `GET {base_url}/list_files.php?deviceId=…&Authorization=…` → JSON **array** of `{name|path, size, modified}`. Keyed by basename.
2. For each local file: upload if it is **not on the server** or **local size > remote size**. Comparison is size‑only (the databases are append‑only logs), and remote `size` is the size of the *extracted* `.sqlite`, not the zip.
3. Zip to `{temp}/{stem}.zip`. The zip name is deliberately stable (no timestamp) so each database maps to exactly one file on the server.
4. `POST {base_url}/upload_and_extract.php` multipart with field `file` (+ form field `deviceId`, same query params). Expects JSON `{success, message, files_extracted}` or `{success: false, error}`.
5. After the run, `POST http://localhost/setEMS` with `{"clouduploaded": <uploaded count>}` — this is the Stratux local web API, used to surface the upload count in the device UI.
6. Exit code is 1 if any file failed, else 0.

Network/JSON errors are logged (with `force=True`) and treated as "no remote files" / "upload failed" rather than raising; the loop in `rb_cloud_sync.sh` will simply retry in 5 minutes.

## OTA versioning

`python/cloud.version` holds a single integer (currently `2`) and is copied to `$(STRATUX_HOME)/cloud.version` on install. Bump it whenever a release should be picked up by the OTA mechanism.
