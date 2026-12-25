# rb-cloud-upload: the uploader on the aircraft

One Python script that runs on RB-01 every five minutes and sends flight logs and recordings to the cloud. Guide: `CLAUDE.md`.

This repository owns this page: update it in the same pull request as the change that makes it wrong. The steps and rules
common to all projects are in the [RB-Avionics tutorial](https://github.com/xiaprojects/rb-platform/blob/main/docs/tutorial/README.md).

## Development box

**Needs:** Python 3.11 or later with `requests`.

```bash
python3 -m venv .venv && .venv/bin/pip install requests
.venv/bin/python .claude/skills/e2e-test/e2e_test.py       # about 10 seconds; -v for the output
```

It runs the real script against a fake server on your computer and never contacts the real one. There are no other tests and
no GitHub Actions yet, so put the output in the pull request. A new behaviour gets a new cycle in that file.

By hand, with a folder of your own:

```bash
cd python && ../.venv/bin/python rb_cloud_sync.py -c rb-cloud.json -s ./logs -t ./tmp -p ./playback -v
```

`rb-cloud.json` in git has only placeholders. Keep it that way: work with a copy outside the repository.

## Bench

**Needs:** a Raspberry Pi with RB-01, internet, and a cloud account used only for tests.

1. Back up `/boot/firmware/rb/rb-cloud.json`, and put the test account there. It holds a token: never show it.
2. Copy the script to `/opt/stratux/bin/`. The service writes no log, so stop it and run the script by hand with `-v`:

   ```bash
   sudo systemctl stop rb_cloud_sync
   python3 /opt/stratux/bin/rb_cloud_sync.py -c /boot/firmware/rb/rb-cloud.json -v
   ```

3. Upload while RB-01 records. Download the file again and open it: `PRAGMA quick_check`, and the number of rows.
4. Unplug the network in the middle of an upload. The next run finishes it and nothing is sent twice.
5. A full disk, a wrong token, a wrong clock: a clear error, and RB-01 goes on recording.
6. Privacy: a flight marked as private is not sent. Check on the server, not only in the log.
7. Start the service, wait two cycles, and look at the processor load.

## Flight

Rarely needed: the aircraft is usually offline in flight. When it is: fly with the uploader running and connected, then compare the
log on the unit with the one in the cloud, row by row. Recording must have no gap at the times of an upload.

## Watch out

- When in doubt, nothing is uploaded: see RBP-002.
- The settings are in one place when installed and are read from another. It is on purpose.
- `flightlog-*.sqlite` and the names of the recordings are [contracts](https://github.com/xiaprojects/rb-platform/blob/main/docs/contracts.md).
