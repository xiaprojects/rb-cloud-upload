#!/usr/bin/env python3
"""
End-to-end test of python/rb_cloud_sync.py against mock_cloud.py.
Runs the real script as a subprocess, cycle after cycle, the way rb_cloud_sync.sh does,
and checks uploads, the audio ordering rules, fault recovery, exit codes and /setEMS.

Usage (from the repo root):  python3 .claude/skills/e2e-test/e2e_test.py [-v] [--keep]
Needs only Python 3 and `requests`. Uses a fresh temp folder; touches nothing else.
"""

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SCRIPT = REPO / 'python' / 'rb_cloud_sync.py'
sys.path.insert(0, str(HERE))
import mock_cloud  # noqa: E402

VERBOSE = '-v' in sys.argv
KEEP = '--keep' in sys.argv
results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + ('' if cond else f'  ({detail})'))


def make_sqlite(path: Path, rows: int):
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE IF NOT EXISTS t (i INTEGER, s TEXT)')
    con.executemany('INSERT INTO t VALUES (?, ?)', [(i, 'x' * 200) for i in range(rows)])
    con.commit()
    con.close()


def make_wav(path: Path, frames: int = 1600, zeros: bool = False):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\0\0' * frames if zeros else bytes(range(256)) * (frames * 2 // 256 + 1))


def run(base, cfg, src, tmp, play):
    cmd = [sys.executable, str(SCRIPT), '-c', str(cfg), '-s', str(src), '-t', str(tmp),
           '-p', str(play), '-u', base, '-e', f'{base}/setEMS', '-v']
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if VERBOSE:
        print(p.stdout, p.stderr, sep='\n')
    return p


def main():
    work = Path(tempfile.mkdtemp(prefix='rb-e2e-'))
    src, tmp, play = work / 'logs', work / 'tmp', work / 'playback'
    for d in (src, tmp, play, play / '.incomplete'):
        d.mkdir(parents=True)
    cfg = work / 'rb-cloud.json'
    cfg.write_text(json.dumps({'device_id': 'TEST', 'authorization': 'TOKEN',
                               'base_url': 'http://unused.invalid'}))
    cloud, server, base = mock_cloud.start(work / 'server')

    try:
        # ---- cycle 1: first upload --------------------------------------------------------
        make_sqlite(src / 'flightlog-20261128115049.0608.sqlite', 50)
        make_sqlite(src / 'flightlog-20261128142220.0165.sqlite', 80)
        for n in ('vrin_20261128142233.wav', 'vrout_20261128142240.wav',
                  'radio_20261128_142300_125600000.wav', 'vrin_20261128145000.wav'):
            make_wav(play / n)
        (play / 'vrin_20261128145603.wav').write_bytes(b'')          # power cut: 0 bytes
        make_wav(play / 'vrin_20261328000000.wav')                    # month 13: bad name
        make_wav(play / 'radio_garbage.wav')                          # bad name
        make_wav(play / '.incomplete' / 'radio_20261128_150000_1.wav')  # still recording
        p = run(base, cfg, src, tmp, play)
        check('cycle 1 exits 0', p.returncode == 0, p.returncode)
        check('cycle 1 uploads both databases',
              sorted(x.name for x in cloud.flight_dir.iterdir()) ==
              ['flightlog-20261128115049.0608.sqlite', 'flightlog-20261128142220.0165.sqlite'])
        got = sorted(x.name for x in cloud.audio_dir.iterdir())
        check('cycle 1 uploads only valid, complete, visible WAVs', got == sorted([
            'vrin_20261128142233.wav', 'vrout_20261128142240.wav',
            'radio_20261128_142300_125600000.wav', 'vrin_20261128145000.wav']), got)
        check('audio written oldest first across prefixes', cloud.audio_write_order == [
            'vrin_20261128142233.wav', 'vrout_20261128142240.wav',
            'radio_20261128_142300_125600000.wav', 'vrin_20261128145000.wav'],
            cloud.audio_write_order)
        check('cycle 1 EMS counts', cloud.ems_posts[-1:] ==
              [{'clouduploaded': 2, 'cloudaudiouploaded': 4}], cloud.ems_posts)
        check('temp ZIPs cleaned up', not list(tmp.glob('*.zip')), list(tmp.iterdir()))

        # ---- cycle 2: nothing new ---------------------------------------------------------
        p = run(base, cfg, src, tmp, play)
        check('cycle 2 exits 0 and uploads nothing', p.returncode == 0 and cloud.ems_posts[-1] ==
              {'clouduploaded': 0, 'cloudaudiouploaded': 0}, cloud.ems_posts[-1])

        # ---- cycle 3: a database grows, an older-than-latest WAV appears -------------------
        make_sqlite(src / 'flightlog-20261128142220.0165.sqlite', 40)
        make_wav(play / 'vrin_20261128120000.wav')   # sorts before server latest: never sent
        p = run(base, cfg, src, tmp, play)
        check('grown database re-uploaded, old WAV ignored', p.returncode == 0 and
              cloud.ems_posts[-1] == {'clouduploaded': 1, 'cloudaudiouploaded': 0},
              cloud.ems_posts[-1])

        # ---- cycle 4: latest_file.php fails for one prefix --------------------------------
        make_wav(play / 'vrout_20261128150000.wav')
        make_wav(play / 'radio_20261128_150010_118030000.wav')
        cloud.fail_latest_prefixes = {'radio'}
        p = run(base, cfg, src, tmp, play)
        check('latest failure -> exit 1', p.returncode == 1, p.returncode)
        check('other prefixes still uploaded, failed prefix skipped',
              (cloud.audio_dir / 'vrout_20261128150000.wav').exists() and
              not (cloud.audio_dir / 'radio_20261128_150010_118030000.wav').exists())
        cloud.fail_latest_prefixes = set()
        p = run(base, cfg, src, tmp, play)
        check('skipped prefix recovered next cycle', p.returncode == 0 and
              (cloud.audio_dir / 'radio_20261128_150010_118030000.wav').exists())

        # ---- cycle 5: a batch over 40 MiB is split into several ZIPs ----------------------
        def big_batch(hour):
            names = [f'vrin_20261128{hour}{m:02d}00.wav' for m in range(3)]
            for n in names:   # ~15 MiB each uncompressed -> 2 per 40 MiB ZIP -> 2 ZIPs
                make_wav(play / n, frames=15 * 1024 * 1024 // 2, zeros=True)
            return names
        big = big_batch(16)
        cloud.audio_zip_count = 0
        p = run(base, cfg, src, tmp, play)
        check('large batch split into 2 ZIPs, all uploaded', p.returncode == 0 and
              cloud.audio_zip_count == 2 and all((cloud.audio_dir / n).exists() for n in big),
              (p.returncode, cloud.audio_zip_count))

        # ---- cycle 6: the 1st of 2 ZIPs fails after writing 1 file -------------------------
        big = big_batch(17)
        cloud.audio_zip_count = 0
        cloud.fail_audio_upload_at, cloud.fail_audio_after_writes = 1, 1
        p = run(base, cfg, src, tmp, play)
        check('audio 500 -> exit 1', p.returncode == 1, p.returncode)
        check('stops at first failed ZIP (later ZIPs not sent)', cloud.audio_zip_count == 1,
              cloud.audio_zip_count)
        check('files written before the 500 are counted',
              cloud.ems_posts[-1]['cloudaudiouploaded'] == 1, cloud.ems_posts[-1])
        cloud.fail_audio_upload_at = None
        p = run(base, cfg, src, tmp, play)
        check('recovery: remaining files uploaded next cycle', p.returncode == 0 and
              all((cloud.audio_dir / n).exists() for n in big) and
              cloud.ems_posts[-1]['cloudaudiouploaded'] == 2, cloud.ems_posts[-1])

        # ---- missing playback folder ------------------------------------------------------
        p = run(base, cfg, src, tmp, work / 'no-such-folder')
        check('missing playback folder is not an error', p.returncode == 0, p.returncode)
    finally:
        server.shutdown()
        if KEEP:
            print(f'kept: {work}')
        else:
            shutil.rmtree(work, ignore_errors=True)

    print(f'\n{sum(results)}/{len(results)} passed')
    sys.exit(0 if all(results) else 1)


if __name__ == '__main__':
    main()
