# Cockpit audio: upload only for flights the pilot selected

Status: **plan, 2026-12-24. Nothing built.** Requirement: `rb-platform`
`requirements/RBP-002-cockpit-audio-privacy.md`. Follows Privacy Mode (#6, roastbeef #245).

## The gap

`get_local_sqlite_files()` skips a flight log with a `.noupload` marker. `sync_audio()` does not look
at the markers: it sends every `vrin_`, `vrout_` and `radio_` file newer than the server's latest.
So with automatic upload off, or a flight switched off, **the cockpit conversation of that flight
is still uploaded** within about five minutes, if the aircraft is online.

**Until this is built**, a pilot who wants privacy must clean the recordings (Settings › Storage)
before the aircraft goes online, or stop the uploader.

## Rule

Audio is opt-in per flight, separate from the flight log:

- A file `<log>.sqlite.audioupload` beside the flight log means "the pilot selected this
  flight's audio". No marker, no upload. It fails to the private side.
- `<log>.sqlite.noupload` wins: a private flight sends neither.
- Automatic upload of flight logs never selects audio.

- The rule covers all three kinds: `vrin_`, `vrout_` and `radio_` (what the radio received). Decided
  by the owner, 2026-12-24.

## Which recording belongs to which flight

The owner's assumption: use the time and date of the flight log. Both names are in UTC.

- Start: the time in `flightlog-YYYYMMDDhhmmss.NNNN.sqlite`.
- End: the last change of the log, never later than the start of the next log.
- A recording is inside if its name time is between the two, ends included.
- Recordings outside every flight stay on the aircraft: before the GPS fix, after the log closed,
  or with the clock not set (rbvoice names those `20260413…`).
- A log is one boot, not one flight. Two legs without a power cycle are selected together.
- Send audio only for a finished log, not the one being written: the pilot decides after
  landing, and the end time is known.

## The trap: "newer than the server's latest" no longer works

Today the server's newest file is the only record of what was sent. Once flights are selected one
by one, that loses data: send Sunday's flight, then select Saturday's, and every Saturday file is
older than the server's latest, so none is ever sent.

Replace it for selected flights with a list on the aircraft, `<log>.sqlite.audiosent`: one file
name per line, written after the server accepts it. Do not use the server's list for this: it
hides recordings the user deleted, so they would be uploaded again.

The server needs no change, except to check that `upload_audio.php` accepts files older than its
latest. The rule "oldest first, stop at the first failure" stays inside one flight.

## Work

| Repository | Work |
|---|---|
| rb-cloud-upload | span and selection functions, `sync_audio()` per selected flight, `.audiosent`, OTA version, CLAUDE.md "Sync protocol" |
| roastbeef | `audio` in `GET/POST /cloud/flights` (`main/cloudflights.go`), an Audio switch per flight in Settings › Cloud, delete both new files with the log (`main/storage.go`), http-api.md, settings-reference.md |
| cloud API | confirm the older-than-latest case with a test; `/latest` stays for old uploaders |

The RB-08 pilot manual (chapter 7.3) and disclaimer (`10-product-addendum.md`) were corrected on
2026-12-24 (both rev 0.2) to describe today's behaviour. Update both again with this feature.

Ship the uploader first: alone, it stops all audio, which is the safe side. Aircraft with the old
uploader keep sending audio until they are updated, so say so in the release notes.

## Tests

Nothing selected; one selected; an older flight selected after a newer one; a private flight with
an audio marker; recordings before, between and after flights; a clock not set; the log being
written; an unreadable log folder (nothing is sent); an upload that fails halfway and resumes.

## To decide

1. Should selecting audio on a private flight switch the flight log on too? Proposed: no, refuse
   it and show why.
2. Audio already on the server from before: offer a delete? The delete call exists; the RB-01 does
   not use it.
