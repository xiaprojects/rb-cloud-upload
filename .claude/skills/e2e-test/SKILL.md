---
name: e2e-test
description: End-to-end test of python/rb_cloud_sync.py against a local stdlib mock of the RB-Cloud API and the Stratux /setEMS endpoint. It runs the real script cycle after cycle and checks flight-log and audio uploads, oldest-first ordering, the name filter, ZIP splitting, stop-at-first-failed-ZIP, recovery, exit codes and the EMS counts. Use after any change to rb_cloud_sync.py, before bumping the OTA version, or when asked whether the uploader works. The repo has no other tests.
allowed-tools: Bash(python3 .claude/skills/e2e-test/e2e_test.py:*)
---

# Uploader end-to-end test

Run from the repo root (needs Python 3 and `requests`, nothing else):

```bash
python3 .claude/skills/e2e-test/e2e_test.py          # PASS/FAIL lines, exit 1 on any FAIL
python3 .claude/skills/e2e-test/e2e_test.py -v       # also print the uploader's own output
python3 .claude/skills/e2e-test/e2e_test.py --keep   # keep the temp folder for inspection
```

It takes about 10 s (one cycle writes ~90 MiB of WAVs to test the 40 MiB split). Everything happens in a fresh temp folder against `127.0.0.1`; it never contacts the real server or `localhost/setEMS`.

## What it covers

| Cycle | Scenario | Contract step (CLAUDE.md) |
|---|---|---|
| 1 | First upload: 2 databases + WAVs of all 3 prefixes; a 0-byte WAV, two bad names (month 13, `radio_garbage`) and a file in `.incomplete/` are not sent; oldest-first order across prefixes; EMS `{2, 4}`; temp ZIPs removed | 1–4, 6–9 |
| 2 | Nothing new: exit 0, EMS `{0, 0}` | 2, 6 |
| 3 | A database grows → re-uploaded; a WAV older than the server's latest is never sent | 2, 6 |
| 4 | `latest_file.php` fails for `radio` → exit 1, other prefixes still go; next cycle recovers | 5, 10 |
| 5 | ~45 MiB batch → 2 ZIPs, all uploaded | 7 |
| 6 | 1st ZIP returns HTTP 500 after writing 1 file → exit 1, 2nd ZIP not sent, the 1 written still counted; next cycle uploads the rest | 8, 10 |
| — | Missing playback folder → not an error | 6 |

## When you change the uploader

- **Behaviour change that matches a server change:** update [mock_cloud.py](mock_cloud.py) first so it matches rb-cloud-php (`../rb-cloud-php/api/upload_audio.php`, `latest_file.php`, `lib/audio.php`, `docs/API.md`), then the assertions. The mock is a test double; the real server is the source of truth.
- **New feature:** add a cycle to [e2e_test.py](e2e_test.py) that would fail without it. Keep each check one line with a clear name.
- **Fault injection** lives on the `MockCloud` object: `fail_latest_prefixes`, `fail_audio_upload_at` + `fail_audio_after_writes`. Add new knobs there rather than special-casing in the handler.

For manual runs, start the mock on its own and point the uploader at it:

```bash
python3 .claude/skills/e2e-test/mock_cloud.py --port 8765 --storage /tmp/claude-…/mock &
cd python && python3 rb_cloud_sync.py -c rb-cloud.json -s ./logs -t ./tmp -p ./playback \
  -u http://127.0.0.1:8765 -e http://127.0.0.1:8765/setEMS -v
```

## Against the real PHP server

`../rb-cloud-php/tests/audio_upload_test.sh` runs the real `api/` under `php -S` with a minted test JWT. The uploader calls script names directly (`*.php`), so `php -S` serves every route it uses, but the upload endpoints need PHP's `zip` extension, which is not installed on this machine (see that script's header for loading it without root via `PHP_ZIP_DIR`). Use it to cross-check the mock when the contract changes.

Report each FAIL with the likely cause and the contract step it breaks.
