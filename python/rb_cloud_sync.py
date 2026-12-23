#!/usr/bin/env python3
"""
SQLite File Sync Uploader
Synchronizes local SQLite files to remote server via HTTP upload,
then uploads new playback WAV recordings (audio pass)
"""

import os
import sys
import glob
import zipfile
import requests
import argparse
import json
import re
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Tuple


# Audio recording prefixes uploaded by the audio pass (files are <prefix>_*.wav)
AUDIO_PREFIXES = ('vrin', 'vrout', 'radio')
DEFAULT_PLAYBACK_FOLDER = '/opt/stratux/www/playback'
DEFAULT_SOURCE_FOLDER = '/var/log'
# A flight log with this file next to it (<name>.sqlite.noupload) is never uploaded
NOUPLOAD_SUFFIX = '.noupload'
DEFAULT_TEMP_FOLDER = '/tmp'
# Stratux local web API that shows the upload counts in the device UI
DEFAULT_EMS_URL = 'http://localhost/setEMS'
# Every audio ZIP must stay under this size (the server accepts 50 MiB)
MAX_AUDIO_ZIP_SIZE = 40 * 1024 * 1024
# Bytes reserved per file for ZIP headers, so the uncompressed bound stays safe
AUDIO_ZIP_ENTRY_OVERHEAD = 1024
# Recording names the server accepts (same rule as rb-cloud-php api/lib/audio.php):
# vrin_/vrout_YYYYMMDDHHMMSS.wav, radio_YYYYMMDD_HHMMSS_<1-10 digit hertz>.wav, real UTC date
AUDIO_NAME_PATTERN = re.compile(
    r'^(?:(?:vrin|vrout)_(\d{8})(\d{6})|radio_(\d{8})_(\d{6})_\d{1,10})\.wav$')


class SQLiteSyncUploader:
    def __init__(self, authorization: str, device_id: str, source_folder: str, temp_folder: str, 
                 base_url: str, verbose: bool = False,
                 playback_folder: str = DEFAULT_PLAYBACK_FOLDER,
                 ems_url: str = DEFAULT_EMS_URL):
        """
        Initialize the SQLite sync uploader
        
        Args:
            device_id: Device identifier
            source_folder: Folder containing *.sqlite files
            temp_folder: Temporary folder for ZIP files
            base_url: Base URL of the upload server
            verbose: Enable verbose logging
            playback_folder: Folder containing the audio recordings (*.wav)
            ems_url: Local endpoint receiving the upload counts (empty disables it)
        """
        self.authorization = authorization
        self.device_id = device_id
        self.source_folder = Path(source_folder).resolve()
        self.temp_folder = Path(temp_folder).resolve()
        self.base_url = base_url.rstrip('/')
        self.verbose = verbose
        # Not created: a missing playback folder just means no audio to upload
        self.playback_folder = Path(playback_folder).resolve()
        self.ems_url = ems_url
        
        # Create folders if they don't exist
        self.source_folder.mkdir(parents=True, exist_ok=True)
        self.temp_folder.mkdir(parents=True, exist_ok=True)
        
        self.log(f"Authorization: {self.authorization}")
        self.log(f"Device ID: {self.device_id}")
        self.log(f"Source folder: {self.source_folder}")
        self.log(f"Temp folder: {self.temp_folder}")
        self.log(f"Base URL: {self.base_url}")
        self.log(f"Playback folder: {self.playback_folder}")
        self.log(f"EMS URL: {self.ems_url or '(disabled)'}")
    
    def log(self, message: str, force: bool = False):
        """Print log message if verbose mode is enabled"""
        if self.verbose or force:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"[{timestamp}] {message}")
    
    def fetch_remote_files(self) -> Dict[str, Dict]:
        """
        Fetch list of files already uploaded to server
        
        Returns:
            Dictionary with filename as key and file info as value
        """
        url = f"{self.base_url}/list_files.php"
        params = {'deviceId': self.device_id,'Authorization': self.authorization}
        
        self.log(f"Fetching remote file list from: {url}")
        
        try:
            response = requests.get(url, params=params, timeout=30)
            response.raise_for_status()
            self.log(response.text)
            data = response.json()

            # Build a dictionary indexed by filename
            remote_files = {}
            files_list = data
            
            for file_info in files_list:
                    filename = file_info.get('name', file_info.get('path', ''))
                    # Extract just the filename if path is provided
                    filename = os.path.basename(filename)
                    remote_files[filename] = {
                        'size': file_info.get('size', 0),
                        'modified': file_info.get('modified', ''),
                        'path': file_info.get('path', '')
                    }
            
            self.log(f"Found {len(remote_files)} remote files")
            return remote_files
            
        except requests.RequestException as e:
            self.log(f"Error fetching remote files: {e}", force=True)
            return {}
        except json.JSONDecodeError as e:
            self.log(f"Error parsing JSON response: {e}", force=True)
            return {}
    
    def get_local_sqlite_files(self) -> List[Path]:
        """
        Get list of all *.sqlite files in source folder
        
        Returns:
            List of Path objects for SQLite files
        """
        patterns = ['*.sqlite', '*.sqlite3']
        sqlite_files = []
        
        for pattern in patterns:
            sqlite_files.extend(self.source_folder.glob(pattern))
        
        sqlite_files = sorted(set(sqlite_files))  # Remove duplicates and sort
        # <name>.sqlite.noupload next to a flight log: the pilot keeps it off
        # RB-Cloud (roastbeef main/cloudflights.go creates and removes it)
        private = [f for f in sqlite_files if Path(str(f) + NOUPLOAD_SUFFIX).exists()]
        sqlite_files = [f for f in sqlite_files if f not in private]
        self.log(f"Found {len(sqlite_files)} local SQLite files, {len(private)} marked {NOUPLOAD_SUFFIX}")
        
        return sqlite_files
    
    def should_upload(self, local_file: Path, remote_files: Dict[str, Dict]) -> bool:
        """
        Determine if local file should be uploaded
        
        Args:
            local_file: Path to local file
            remote_files: Dictionary of remote files
        
        Returns:
            True if file should be uploaded, False otherwise
        """
        filename = local_file.name
        local_size = local_file.stat().st_size
        
        if filename not in remote_files:
            self.log(f"  → File not on server, will upload")
            return True
        
        remote_size = remote_files[filename]['size']
        
        if local_size > remote_size:
            self.log(f"  → Local file larger ({local_size} > {remote_size} bytes), will upload")
            return True
        
        self.log(f"  → File up to date (local: {local_size}, remote: {remote_size} bytes)")
        return False
    
    def create_zip(self, sqlite_file: Path) -> Optional[Path]:
        """
        Create ZIP archive of SQLite file
        
        Args:
            sqlite_file: Path to SQLite file to compress
        
        Returns:
            Path to created ZIP file, or None on error
        """
        zip_filename = f"{sqlite_file.stem}.zip" # We want to have 1 file on the server and locally_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        zip_path = self.temp_folder / zip_filename
        
        try:
            self.log(f"  Creating ZIP: {zip_filename}")
            
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                # Add file to ZIP with just the filename (no path)
                zipf.write(sqlite_file, arcname=sqlite_file.name)
            
            zip_size = zip_path.stat().st_size
            original_size = sqlite_file.stat().st_size
            compression_ratio = (1 - zip_size / original_size) * 100 if original_size > 0 else 0
            
            self.log(f"  ZIP created: {zip_size} bytes ({compression_ratio:.1f}% compression)")
            return zip_path
            
        except Exception as e:
            self.log(f"  Error creating ZIP: {e}", force=True)
            return None
    
    def upload_file(self, zip_file: Path) -> bool:
        """
        Upload ZIP file to server
        
        Args:
            zip_file: Path to ZIP file to upload
        
        Returns:
            True if upload successful, False otherwise
        """
        url = f"{self.base_url}/upload_and_extract.php"
        params = {'deviceId': self.device_id,'Authorization': self.authorization}

        
        try:
            self.log(f"  Uploading to: {url}")
            
            with open(zip_file, 'rb') as f:
                files = {'file': (zip_file.name, f, 'application/zip')}
                data = {'deviceId': self.device_id}
                
                response = requests.post(url, params=params, files=files, data=data, timeout=300)
                response.raise_for_status()
                
                result = response.json()
                
                if result.get('success', False):
                    self.log(f"  ✓ Upload successful: {result.get('message', '')}")
                    self.log(f"    Files extracted: {result.get('files_extracted', 'N/A')}")
                    return True
                else:
                    self.log(f"  ✗ Upload failed: {result.get('error', 'Unknown error')}", force=True)
                    return False
                    
        except requests.RequestException as e:
            self.log(f"  ✗ Upload error: {e}", force=True)
            return False
        except json.JSONDecodeError as e:
            self.log(f"  ✗ Error parsing response: {e}", force=True)
            return False
    
    def cleanup_temp_file(self, zip_file: Path):
        """Remove temporary ZIP file"""
        try:
            if zip_file.exists():
                zip_file.unlink()
                self.log(f"  Cleaned up temp file: {zip_file.name}")
        except Exception as e:
            self.log(f"  Warning: Could not delete temp file: {e}")
    
    # ------------------------------------------------------------------
    # Audio pass
    # ------------------------------------------------------------------

    def fetch_latest_audio(self, prefix: str) -> Tuple[bool, Optional[str]]:
        """
        Ask the server for the newest audio file it holds for a prefix

        Args:
            prefix: Recording prefix (vrin, vrout, radio)

        Returns:
            (ok, filename): ok is False on any error (the prefix must be
            skipped this cycle); filename is None if the server has none
        """
        url = f"{self.base_url}/latest_file.php"
        params = {'deviceId': self.device_id, 'filetype': 'audio',
                  'prefix': prefix, 'Authorization': self.authorization}

        self.log(f"Fetching latest '{prefix}' audio file from: {url}")

        try:
            response = requests.get(url, params=params, timeout=30)
            response.raise_for_status()
            self.log(response.text)
            data = response.json()
        except requests.RequestException as e:
            self.log(f"Error fetching latest '{prefix}' audio file: {e}", force=True)
            return False, None
        except json.JSONDecodeError as e:
            self.log(f"Error parsing latest '{prefix}' audio JSON response: {e}", force=True)
            return False, None

        if not isinstance(data, dict) or 'file' not in data:
            self.log(f"Unexpected latest '{prefix}' audio response: {data}", force=True)
            return False, None

        filename = data.get('file')
        if filename:
            filename = os.path.basename(str(filename))
        else:
            filename = None
        self.log(f"  Latest '{prefix}' on server: {filename}")
        return True, filename

    @staticmethod
    def audio_name_part(filename: str, prefix: str) -> str:
        """Return the part of a recording name after '<prefix>_'"""
        marker = f"{prefix}_"
        return filename[len(marker):] if filename.startswith(marker) else filename

    @staticmethod
    def audio_sort_key(audio_file: Path) -> Tuple[str, str]:
        """
        Chronological sort key for a recording, across prefixes

        vrin/vrout are <p>_YYYYMMDDHHMMSS.wav, radio is
        radio_YYYYMMDD_HHMMSS_<hz>.wav: the first 14 digits after the
        prefix's '_' are the UTC timestamp in both cases.
        """
        name = audio_file.name
        part = name.split('_', 1)[1] if '_' in name else name
        digits = ''.join(c for c in part if c.isdigit())[:14]
        return digits, name

    @staticmethod
    def is_valid_audio_name(filename: str) -> bool:
        """
        True if the server would accept this recording name

        Checking locally keeps a badly named file from being sent (and
        rejected) every cycle when it is the newest of its prefix.
        """
        m = AUDIO_NAME_PATTERN.match(filename)
        if not m:
            return False
        date, clock = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        try:
            datetime.strptime(date + clock, '%Y%m%d%H%M%S')
        except ValueError:
            return False
        return True

    def get_new_audio_files(self, prefix: str, latest: Optional[str]) -> List[Path]:
        """
        List local '<prefix>_*.wav' recordings newer than the server's latest

        Args:
            prefix: Recording prefix (vrin, vrout, radio)
            latest: Newest filename on the server for this prefix, or None

        Returns:
            List of Path objects to upload (non-recursive, 0-byte files skipped)
        """
        marker = f"{prefix}_"
        latest_part = self.audio_name_part(latest, prefix) if latest else None
        picked = []

        try:
            entries = list(os.scandir(self.playback_folder))
        except OSError as e:
            self.log(f"Error listing playback folder: {e}", force=True)
            return []

        for entry in entries:
            name = entry.name
            if not (name.startswith(marker) and name.endswith('.wav')):
                continue
            if not self.is_valid_audio_name(name):
                self.log(f"  Skipping badly named file: {name}")
                continue
            try:
                if not entry.is_file():
                    continue
                size = entry.stat().st_size
            except OSError as e:
                self.log(f"  Warning: could not stat {name}: {e}")
                continue
            if size == 0:
                self.log(f"  Skipping empty file: {name}")
                continue
            if latest_part is not None and name[len(marker):] <= latest_part:
                continue
            picked.append(Path(entry.path))

        self.log(f"Found {len(picked)} new '{prefix}' recordings")
        return picked

    def group_audio_files(self, audio_files: List[Path]) -> Tuple[List[List[Path]], int]:
        """
        Split recordings (already sorted oldest first) into ZIP-sized groups

        A new group starts when the uncompressed sizes (plus a per-file
        header allowance) would pass MAX_AUDIO_ZIP_SIZE, so every ZIP stays
        under the limit whatever deflate achieves.

        Returns:
            (groups, too_large): too_large is the count of files skipped
            because a single file would pass the limit
        """
        groups: List[List[Path]] = []
        current: List[Path] = []
        current_size = 0
        too_large = 0

        for audio_file in audio_files:
            try:
                size = audio_file.stat().st_size + AUDIO_ZIP_ENTRY_OVERHEAD
            except OSError as e:
                self.log(f"  Warning: could not stat {audio_file.name}: {e}", force=True)
                continue
            if size > MAX_AUDIO_ZIP_SIZE:
                self.log(f"  Skipping {audio_file.name}: larger than the "
                         f"{MAX_AUDIO_ZIP_SIZE} byte ZIP limit", force=True)
                too_large += 1
                continue
            if current and current_size + size > MAX_AUDIO_ZIP_SIZE:
                groups.append(current)
                current, current_size = [], 0
            current.append(audio_file)
            current_size += size

        if current:
            groups.append(current)
        return groups, too_large

    def create_audio_zip(self, audio_files: List[Path], index: int) -> Optional[Path]:
        """
        Create audio_<index>.zip with the given recordings, stored by basename

        Returns:
            Path to created ZIP file, or None on error
        """
        zip_path = self.temp_folder / f"audio_{index}.zip"

        try:
            self.log(f"  Creating ZIP: {zip_path.name} ({len(audio_files)} files)")
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zipf:
                for audio_file in audio_files:
                    zipf.write(audio_file, arcname=audio_file.name)
            self.log(f"  ZIP created: {zip_path.stat().st_size} bytes")
            return zip_path
        except Exception as e:
            self.log(f"  Error creating ZIP: {e}", force=True)
            self.cleanup_temp_file(zip_path)
            return None

    def upload_audio_zip(self, zip_file: Path) -> Dict:
        """
        Upload an audio ZIP file to the server

        The server writes the recordings oldest first. It reports bad entries
        in 'rejected' and goes on; an I/O failure stops it at that file (HTTP
        500), still listing what it had written so far.

        Returns:
            {'ok': bool, 'written': n, 'skipped': m, 'rejected': r}
        """
        url = f"{self.base_url}/upload_audio.php"
        params = {'deviceId': self.device_id, 'Authorization': self.authorization}
        outcome = {'ok': False, 'written': 0, 'skipped': 0, 'rejected': 0}

        try:
            self.log(f"  Uploading to: {url}")

            with open(zip_file, 'rb') as f:
                files = {'file': (zip_file.name, f, 'application/zip')}
                data = {'deviceId': self.device_id}
                response = requests.post(url, params=params, files=files, data=data, timeout=300)
        except requests.RequestException as e:
            self.log(f"  ✗ Upload error: {e}", force=True)
            return outcome
        except OSError as e:
            self.log(f"  ✗ Error reading ZIP: {e}", force=True)
            return outcome

        try:
            result = response.json()
        except ValueError:
            result = None
        if not isinstance(result, dict):
            self.log(f"  ✗ Upload failed: HTTP {response.status_code}: {response.text[:200]}",
                     force=True)
            return outcome

        # Counted even on failure: a 500 still lists the files written before it
        outcome['written'] = len(result.get('written') or [])
        outcome['skipped'] = len(result.get('skipped') or [])
        rejected = result.get('rejected') or []
        outcome['rejected'] = len(rejected)
        for item in rejected:
            if isinstance(item, dict):
                self.log(f"  Rejected by server: {item.get('file')} ({item.get('reason')})",
                         force=True)
            else:
                self.log(f"  Rejected by server: {item}", force=True)

        if response.ok and result.get('success', False):
            outcome['ok'] = True
            self.log(f"  ✓ Upload successful: {outcome['written']} written, "
                     f"{outcome['skipped']} skipped, {outcome['rejected']} rejected")
        else:
            self.log(f"  ✗ Upload failed (HTTP {response.status_code}): "
                     f"{result.get('error', 'Unknown error')}; "
                     f"{outcome['written']} written before the failure", force=True)
        return outcome

    def sync_audio(self, cleanup: bool = True) -> Dict[str, int]:
        """
        Upload playback recordings newer than the server's latest per prefix

        No state is kept on the device: the server's newest file per prefix
        is the only record of what was sent.

        Args:
            cleanup: Delete temporary ZIP files after upload

        Returns:
            Dictionary with statistics (uploaded, skipped, failed, total)
        """
        stats = {'uploaded': 0, 'skipped': 0, 'failed': 0, 'total': 0}

        self.log("=" * 70, force=True)
        self.log("Starting audio synchronization", force=True)
        self.log("=" * 70, force=True)

        if not self.playback_folder.is_dir():
            self.log(f"Playback folder not found, skipping audio: {self.playback_folder}")
            return stats

        picked: List[Path] = []
        for prefix in AUDIO_PREFIXES:
            ok, latest = self.fetch_latest_audio(prefix)
            if not ok:
                # Never treat an error as "server has nothing": that would re-send everything
                self.log(f"Skipping '{prefix}' recordings this cycle", force=True)
                stats['failed'] += 1
                continue
            picked.extend(self.get_new_audio_files(prefix, latest))

        picked.sort(key=self.audio_sort_key)
        stats['total'] = len(picked)

        if not picked:
            self.log("No new audio recordings to upload", force=True)
            return stats

        groups, too_large = self.group_audio_files(picked)
        stats['skipped'] += too_large

        for idx, group in enumerate(groups, 1):
            self.log(f"\n[{idx}/{len(groups)}] Audio ZIP: {group[0].name} .. {group[-1].name}",
                     force=True)

            zip_file = self.create_audio_zip(group, idx)
            result = self.upload_audio_zip(zip_file) if zip_file else None

            if cleanup and zip_file:
                self.cleanup_temp_file(zip_file)

            if result is not None:
                stats['uploaded'] += result['written']
                stats['skipped'] += result['skipped'] + result['rejected']

            if result is None or not result['ok']:
                # Later ZIPs hold newer files: sending them now would move the
                # server's latest past the files of this ZIP, losing them for good
                stats['failed'] += 1
                self.log(f"Stopping audio upload, {len(groups) - idx} ZIP(s) not sent; "
                         f"retrying next cycle", force=True)
                break

        self.log("\n" + "=" * 70, force=True)
        self.log("Audio synchronization complete", force=True)
        self.log("=" * 70, force=True)
        self.log(f"New recordings: {stats['total']}", force=True)
        self.log(f"Uploaded: {stats['uploaded']}", force=True)
        self.log(f"Skipped: {stats['skipped']}", force=True)
        self.log(f"Failed: {stats['failed']}", force=True)

        return stats

    def post_stats_to_endpoint(self, stats: Dict[str, int],
                               audio_stats: Optional[Dict[str, int]] = None) -> bool:
        """
        Post upload statistics to remote endpoint
        
        Args:
            stats: Dictionary containing upload statistics
            audio_stats: Dictionary containing audio upload statistics
        
        Returns:
            True if POST successful, False otherwise
        """
        url = self.ems_url
        if not url:
            self.log("EMS URL not set, not posting stats")
            return True
        payload = {"clouduploaded": stats['uploaded'],
                   "cloudaudiouploaded": audio_stats['uploaded'] if audio_stats else 0}
        
        try:
            self.log(f"Posting stats to: {url}")
            response = requests.post(url, json=payload, timeout=30)
            response.raise_for_status()
            self.log(f"✓ Stats posted successfully: {response.text}")
            return True
        except requests.RequestException as e:
            self.log(f"✗ Error posting stats: {e}", force=True)
            return False
    
    def sync(self, cleanup: bool = True) -> Dict[str, int]:
        """
        Perform synchronization of SQLite files
        
        Args:
            cleanup: Delete temporary ZIP files after upload
        
        Returns:
            Dictionary with statistics (uploaded, skipped, failed)
        """
        stats = {'uploaded': 0, 'skipped': 0, 'failed': 0, 'total': 0}
        
        self.log("=" * 70, force=True)
        self.log("Starting synchronization", force=True)
        self.log("=" * 70, force=True)
        
        # Fetch remote file list
        remote_files = self.fetch_remote_files()
        
        # Get local SQLite files
        local_files = self.get_local_sqlite_files()
        stats['total'] = len(local_files)
        
        if not local_files:
            self.log("No SQLite files found in source folder", force=True)
            return stats
        
        # Process each file
        for idx, sqlite_file in enumerate(local_files, 1):
            self.log(f"\n[{idx}/{stats['total']}] Processing: {sqlite_file.name}", force=True)
            
            # Check if upload is needed
            if not self.should_upload(sqlite_file, remote_files):
                stats['skipped'] += 1
                continue
            
            # Create ZIP
            zip_file = self.create_zip(sqlite_file)
            if not zip_file:
                stats['failed'] += 1
                continue
            
            # Upload
            if self.upload_file(zip_file):
                stats['uploaded'] += 1
            else:
                stats['failed'] += 1
            
            # Cleanup
            if cleanup:
                self.cleanup_temp_file(zip_file)
        
        # Print summary
        self.log("\n" + "=" * 70, force=True)
        self.log("Synchronization complete", force=True)
        self.log("=" * 70, force=True)
        self.log(f"Total files: {stats['total']}", force=True)
        self.log(f"Uploaded: {stats['uploaded']}", force=True)
        self.log(f"Skipped: {stats['skipped']}", force=True)
        self.log(f"Failed: {stats['failed']}", force=True)
        
        return stats


def load_config_file(config_path: str) -> Dict:
    """
    Load configuration from JSON file
    
    Args:
        config_path: Path to JSON configuration file
    
    Returns:
        Dictionary with configuration values
    """
    try:
        config_file = Path(config_path).resolve()
        if not config_file.exists():
            print(f"Error: Configuration file not found: {config_file}", file=sys.stderr)
            sys.exit(1)
        
        with open(config_file, 'r') as f:
            config = json.load(f)
        
        return config
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in configuration file: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: Could not read configuration file: {e}", file=sys.stderr)
        sys.exit(1)


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(
        description='Synchronize SQLite files to remote server',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --config config.json --source /data/logs --temp /tmp/upload
  %(prog)s -c config.json -s ./logs -t ./temp -v
  %(prog)s -c config.json -s ./logs -t ./temp -p ./playback -v
        """
    )
    
    parser.add_argument('-c', '--config', required=True,
                        help='Path to JSON configuration file (device_id, base_url, authorization, '
                             'source_folder, temp_folder, playback_folder, ems_url)')
    parser.add_argument('-s', '--source',
                        help='Source folder containing *.sqlite files (overrides config file '
                             f'value source_folder, default {DEFAULT_SOURCE_FOLDER})')
    parser.add_argument('-t', '--temp',
                        help='Temporary folder for ZIP files (overrides config file '
                             f'value temp_folder, default {DEFAULT_TEMP_FOLDER})')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Enable verbose logging')
    parser.add_argument('--keep-temp', action='store_true',
                        help='Keep temporary ZIP files after upload')
    
    # Optional command-line overrides (for backward compatibility)
    parser.add_argument('-a', '--authorization',
                        help='Authorization (overrides config file value)')
    parser.add_argument('-d', '--device-id',
                        help='Device identifier (overrides config file value)')
    parser.add_argument('-u', '--url',
                        help='Base URL of upload server (overrides config file value)')
    parser.add_argument('-p', '--playback',
                        help='Folder containing audio recordings (overrides config file '
                             f'value playback_folder, default {DEFAULT_PLAYBACK_FOLDER})')
    parser.add_argument('-e', '--ems-url',
                        help='Local endpoint for the upload counts (overrides config file '
                             f'value ems_url, default {DEFAULT_EMS_URL}; "" disables it)')
    
    args = parser.parse_args()
    
    # Load configuration from file
    config = load_config_file(args.config)
    
    # Extract values from config, use command-line overrides if provided
    authorization = args.authorization or config.get('authorization')
    device_id = args.device_id or config.get('device_id')
    base_url = args.url or config.get('base_url')
    playback_folder = args.playback or config.get('playback_folder') or DEFAULT_PLAYBACK_FOLDER
    source_folder = args.source or config.get('source_folder') or DEFAULT_SOURCE_FOLDER
    temp_folder = args.temp or config.get('temp_folder') or DEFAULT_TEMP_FOLDER
    # An explicit empty string (flag or config) disables the stats POST
    if args.ems_url is not None:
        ems_url = args.ems_url
    else:
        ems_url = config.get('ems_url', DEFAULT_EMS_URL)
    
    # Validate required configuration values
    if not authorization:
        print("Error: 'authorization' not provided in config file or command line", file=sys.stderr)
        sys.exit(1)
    if not device_id:
        print("Error: 'device_id' not provided in config file or command line", file=sys.stderr)
        sys.exit(1)
    if not base_url:
        print("Error: 'base_url' not provided in config file or command line", file=sys.stderr)
        sys.exit(1)
    
    # Create uploader instance
    uploader = SQLiteSyncUploader(
        authorization=authorization,
        device_id=device_id,
        source_folder=source_folder,
        temp_folder=temp_folder,
        base_url=base_url,
        verbose=args.verbose,
        playback_folder=playback_folder,
        ems_url=ems_url
    )
    
    # Perform sync
    stats = uploader.sync(cleanup=not args.keep_temp)
    
    # Audio pass, after the flight logs
    audio_stats = uploader.sync_audio(cleanup=not args.keep_temp)
    
    # Post statistics to endpoint
    uploader.post_stats_to_endpoint(stats, audio_stats)
    
    # Exit with error code if any failures
    sys.exit(0 if stats['failed'] == 0 and audio_stats['failed'] == 0 else 1)


if __name__ == '__main__':
    main()
