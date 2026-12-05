---
name: release
description: Release checklist for the RB-01 cloud uploader - run the end-to-end test, bump python/ota/cloud.version, install on a device and build the OTA package (cloud-<version>-<date>.tgz) that rb-cloud-php serves from api/updates/. Use when the user asks to release, ship to devices, bump the version, make an OTA package, or deploy rb_cloud_sync to an RB-01.
---

# Releasing rb-cloud-upload

The OTA mechanism picks up a new release only when the integer in [python/ota/cloud.version](../../../python/ota/cloud.version) increases. The OTA updater itself is not in any of these repos.

## 1. Verify

```bash
python3 .claude/skills/e2e-test/e2e_test.py
```

All PASS, or stop. Then `git diff` the deployment glue: `rb_cloud_sync.sh`, `rb_cloud_sync.service`, `rb-cloud.json`, `Makefile`. A change to the config keys must keep old device configs working (they live on `/boot/firmware/rb/rb-cloud.json` and are never overwritten): new keys need a default in `rb_cloud_sync.py`.

## 2. Bump the version

One integer, no trailing newline (keep the existing format). Bump it once per release, not per commit. Update the "currently `N`" in CLAUDE.md's OTA section in the same commit.

## 3. Install on a device (as root on the Pi)

```bash
cd python && sudo make install
```

Known issue (2026-12-05): the Makefile does `cp -f cloud.version` from `python/`, but the file now lives in `python/ota/`, so `make install` fails at that line. Ask the maintainer before changing either path; the OTA script also reads `cloud.version` from its working directory.

The service reads `/boot/firmware/rb/rb-cloud.json`, not the `www/settings` copy the Makefile installs (intentional, see CLAUDE.md). `make install` does not restart the running service: `sudo systemctl restart rb_cloud_sync`.

## 4. Build the OTA package (on the device, after install)

[python/ota/create_ota_package.sh](../../../python/ota/create_ota_package.sh) tars the **installed** files, so run it on the device after step 3, from a folder holding `cloud.version`:

```
lib/systemd/system/rb_cloud_sync.service
opt/stratux/bin/rb_cloud_sync.py
opt/stratux/bin/rb_cloud_sync.sh
opt/stratux/cloud.version
```

Output: `cloud-<version>-<YYYYMMDD>.tgz`. Check it with `tar -tzf` against the list above (that is the layout of `../rb-cloud-php/api/updates/cloud-3-20261112.tgz`). It must never contain `rb-cloud.json`: that would overwrite device credentials.

## 5. Publish

The package goes into rb-cloud-php `api/updates/` and is listed by `list_ota.php` (`GET /updates/{deviceId}`). Publishing to the server is the maintainer's step: hand over the file and do not upload or deploy it yourself unless asked.

## 6. After an audio or protocol change

The device and server must agree. If the change needs a server change, confirm rb-cloud-php is deployed first (its `smoke-test` skill checks production), otherwise devices on the new version will fail every cycle and exit 1.
