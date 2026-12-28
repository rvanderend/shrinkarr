# Changelog

## Unreleased

- **Check earlier conversions for missing picture:** 1.0.11 no longer lets a damaged source end up as a file with part of its picture missing, but files converted before that were never looked at again. *Settings → Encoding* now checks them, one at a time and only while nothing is being converted. The index of a file (a tenth of a second) is enough for nearly all of them, only the ones that stand out are read completely. A damaged file is repaired right away if you want: the kept original goes back and is converted again, or without one the file is marked as broken (see below). Only then the next file follows. Each one is reported in the list and as a notification. Less than 15 missing seconds, or sound that goes on for minutes after the picture, can come from the source: those are only shown, with a button to repair them. A kept original is not deleted while its converted file still has to be checked or looks damaged.
- **Mark a file as broken**, from its details in the library or from the history. A kept original is put back. Otherwise Shrinkarr looks for another release and has Sonarr/Radarr download it first; the broken file stays until the new copy is imported over it. The release has to pass the quality profile (the existing file is the only objection that is set aside), have the languages of the broken file, and be no larger in resolution than needed. A failed download gives the next release, and the one the file came from is tried once more as a last resort (the conversion may have done the damage). Without a suitable one the search is repeated every day. The History page lists the broken files and how far each one is, and you get a notification when one is replaced or needs a look.

## 1.0.13

- **A calendar on the History page:** per day what was converted (and how much that saved), what failed or was skipped, when the queue is expected to get to the files that wait, and when kept originals are deleted. Click a day for the titles, with the same buttons as in the list (*Undo*, *Try again*…). *All* shows the list as before; your choice is remembered per browser. The planned days are an estimate, from the expected durations and your time windows.
- Designarr 0.4.0. The icons, messages and side panel now come from Designarr too, instead of our own copies.

## 1.0.12

- **A worker for the 3D office** of [Media Server Dashboard Extended](https://github.com/freelancer381/media-server-dashboard-extended): `/api/office` says what Shrinkarr is doing, and `flexcrew/` has the worker with a press on its desk. See the README.
- Home Assistant card: the reason the graphics card is limited is escaped too, like every other text from the server.

## 1.0.11

- **A picture that stops halfway is noticed:** ffmpeg goes on after decoding errors and still reports success, and only the duration was checked, which is right as long as the sound is complete. So a damaged file could be replaced by one with most of its picture missing. Now the number of frames is checked too. When some are missing after hardware decoding, the conversion is tried again with software decoding; if they are still missing, the job fails as *damaged* and the original stays.
- **Closed captions are really kept:** they were never recognised, so the step that saves them as an SRT track never ran and they disappeared with the old video stream. Captions without any text no longer stand in the way of a conversion, and *Cancel* and the check for a hanging ffmpeg now work during this step too.
- **Subtitles no longer switch themselves on:** when none of several subtitle (or audio) tracks was the default, ffmpeg made the first one the default. Every track now keeps its own flags.
- **Being watched in Plex** now also counts while Plex transcodes: such a session doesn't name the file, so the file could be replaced during playback.
- **Kept originals don't get lost:** removing a conversion from the history only takes it off the list (it asks first when the original is still kept, and the total saved stays right); a kept original that can't be deleted because the storage is offline stays on the list; and a restart just after a file was replaced finishes that job instead of forgetting the original.
- **The queue waits for the storage:** with the media share offline, every job was skipped within seconds as *read-only*, and automatic ones were left alone for a week. Now the queue shows that the storage is not available and goes on when it is back.
- **Undo** no longer replaces a newer version that Sonarr or Radarr downloaded in the meantime.
- **A newer download is never overwritten:** when Sonarr or Radarr put a better version in place while the new file was being copied (minutes for a big file), it was replaced by the converted old one. Now the file, its new name and whether someone is watching are checked again right before the swap.
- **A restart or power cut while replacing** is sorted out at the next start, at any moment: the new version is finished, or the original is put back. Before, the original could be left in the folder with kept originals without the app knowing, or a temporary file stayed behind.
- **A file with more than one video track is left alone:** only the first was converted, and that can be a still picture.
- **Variable frame rate:** ffmpeg leaves out frames of such files, and then a healthy file was called damaged, with a button to delete it. Now it is converted again with finer timing, which keeps every frame.
- **Cancel** and *Pause* also work while the job is still being prepared or the disks spin up. A job whose end could not be stored (disk full) no longer stays *running*.
- **Undo** finds a converted file that Radarr or Sonarr gave another name, and refuses when there is another version under another name.
- Very long file names no longer fail at the end; originals are kept next to the file when the root folder is read-only; imports are tried again when Sonarr or Radarr didn't answer; *Start now* ends when only automatic jobs are waiting.
- **Measuring several movies for Shrink anyway:** with *Show → Shrink anyway*, selecting movies now gives *Measure quality*, which measures them one after the other in the background (*All not measured* picks the ones without a result). The tiles show the outcome. A conversion waits for the measurement that is running and then goes first (before, both could run at the same time and run out of memory on a small machine), *Stop* drops the ones still waiting, and nothing is converted by itself.
- **Shrink anyway for several movies:** in the same selection, *Shrink anyway* queues the movies whose measurement reached the target with enough gain, after a confirm with the total size before and after. Movies without a measurement are left out. Before, every movie had to be opened to measure and to queue it. Both by svdtoorren. (#23, #24)

Security:

- **The login could be bypassed** by anyone who could reach the port, with a made-up `Host` header (CVE-2026-48710 in Starlette). The check no longer looks at that header, and Starlette is updated.
- **Stored keys only go to their own server.** The connection test could send the stored Sonarr, Radarr or Plex key to any address. With another host name in the address, the key (and the SMTP password with another mail server) now has to be filled in again.
- **Other websites can't give Shrinkarr orders** through your browser any more. A script that changes something needs the `X-Api-Key` header, `?apikey=` or `Content-Type: application/json`; Home Assistant and the webhooks keep working.
- Settings are checked on the server; a made-up value could run a script in the Home Assistant card.
- With the login on, the API key can no longer change the login or replace itself.
- Trying many passwords at the same time no longer gets around the delay after a wrong one. The data folder, with the keys, is readable for the service only (after an update with the install script).

## 1.0.10

- **Measuring for Shrink anyway runs in the background:** at 4K it can take ten minutes, longer than a phone or a reverse proxy keeps a request open, so the panel showed *Load failed* while the server went on measuring. Now *Measure quality* starts the measurement and the panel says it is running; it can be closed, and the result shows up in it (and on the tile) when it is done. (#18)
- A measurement that reaches the VMAF target but saves too little (grain can make the new version as large as the original, or larger) now counts as *Too little gain* right away, instead of offering to shrink to a larger size. Measurements from 1.0.8 and 1.0.9 are shown the same way. (#18)

## 1.0.9

- **Finding them:** the library filter *Show* has *Shrink anyway*, with the movies that qualify, biggest gain first. A tile shows a rough guess (*not measured yet*) until the movie is measured in its detail panel, then the measured size and VMAF, or that the target is out of reach. Under *Already efficient* such a movie says *Efficient, can shrink anyway*. Before, they could only be found by opening every movie. (#18)

## 1.0.8

- **Shrink anyway:** a movie whose video is already HEVC or AV1 but has a high bitrate (a remux, an untouched 4K stream) gets *Shrink anyway* in its detail panel. Instead of a preset, the quality value is measured per file with VMAF on a few fragments, so the new version reaches a target (VMAF 95 by default, Settings → Encoding); the expected size is shown before the confirm. Files with a normal bitrate and files Shrinkarr encoded itself don't get the option. When the target is out of reach or the gain is too small, the original stays. Dolby Vision is dropped (HDR10 stays); profile 5 is skipped. Needs an ffmpeg with libvmaf next to jellyfin-ffmpeg: `SHRINKARR_VMAF=1` with the install script installs one (see the README). (#18)
- After an attempt that missed the VMAF target or gave too little gain, *Measure again* tries once more, for example after lowering the target. (#18)

## 1.0.7

- **A hanging conversion no longer holds up the queue:** when ffmpeg makes no progress (frames, time and output size stay the same) for 5 minutes, it is stopped. A hanging hardware decoder (seen with `h264_qsv` on an old 540p file) kept ffmpeg alive without output or an exit code, so the job stayed at 0% forever, also after a restart. Now the conversion is tried again with software decoding, and if that hangs too, the job fails with *ffmpeg made no progress for 5 minutes* and the next one starts. The time can be changed with `FFMPEG_STALL_TIMEOUT` (seconds, `0` turns it off). (#20)
- **Cancel** now also stops a hanging conversion: ffmpeg gets 10 seconds after the stop signal, and is then killed. Before, a decoder stuck in a loop ignored the signal, so *Cancel* did nothing and the job kept running. (#20)

## 1.0.6

- **Codec in the file name** (Settings → Encoding, off by default): a converted file gets the words for what changed, in the style of its name: `x264` → `x265`, `H.264` → `H.265`, `AVC` → `HEVC`, and `DTS…` → `DDP5.1` when every DTS track became E-AC3. Title, quality, source and release group stay, and a name without such a word stays as it is. Subtitles, `.nfo` and artwork with the same name are renamed along, and *Undo* puts them back. (#16)
- **Earlier conversions:** under the same option, *Check earlier conversions* lists the converted files whose name would change, read from the `SHRINKARR` tag in each file (so the same rules apply), and renames them after a confirm, the same way as after a conversion. (#16)
- **New path, same monitoring:** when a file gets a new path (a new name, or `.avi`/`.mp4` → `.mkv`), Sonarr/Radarr first get the new file through a manual import with the quality, languages and release group of the old one, and only then a rescan. Before, the rescan dropped the old file as *missing from disk* while the movie still pointed to it, and Radarr with *Unmonitor deleted movies* on unmonitored the movie. If that still happens, Shrinkarr monitors it again. *Undo* uses the same order. (#16)
- **Move to the top** now also works for an automatic job: it becomes a manual job, so its time window and delay no longer hold it back (before, the worker skipped it and started the next manual job). An automatic job at the top keeps the button for this.
- **Tried files no longer count as to do:** a file whose conversion gave too little gain (or grew), or that turned out to be damaged, kept its rough estimate, so the library showed *To save ~4.9 GB* when everything had been done, and *Shrink* on a whole title queued it again. Shrinkarr now remembers the outcome per file (kept apart from the history, so *Clear failed/skipped* doesn't forget it; jobs from before are read once from their messages). Such a file counts as nothing to save, its tile says *Too little gain* or *Damaged*, automatic mode leaves it alone, and the detail view says why, with the presets: another preset, a lower minimum savings or a new file (another size) makes it count again. *Try again* in the history still works. With nothing left the library card says *Nothing left* instead of *~0 kB*, and so does the Home Assistant card (*Nothing left to save* in the compact one) instead of *0 MB*.
- Switching the preset in the detail view kept the selection of the previous preset, so files that only become convertible with the new preset stayed unselected (0 kB).
- When the new version is larger than the original, the job message now says so (*The new version was 55% larger*) instead of *Too little gain (-55%, at least 15%)*.
- The estimate of a movie (or series) that is already queued or being converted showed 0 kB and 0%, because only files without a job are selected. It now shows the estimate for the queued files, and *Already in the queue* or *Being converted now* in place of the disabled *Shrink* button.
- When loading the library fails (for example Sonarr or Radarr is still starting after a reboot), Shrinkarr tries again every 30 seconds instead of after 15 minutes, so the *ConnectError* message goes away by itself.
- The progress of a conversion stayed at a few percent, with a speed that kept dropping and an estimate of hours, when a subtitle track ends early (one line near the start): ffmpeg's time stops at its last line. The progress now follows the frames when they are further along.
- **Delete and search again** now first puts the release of the damaged file on the blocklist in Sonarr/Radarr (by marking its download as failed). Before, the search often grabbed the same broken release again. A file that did not come in through a download is only deleted and searched for, as before; the job message says which of the two happened.
- History: failed jobs are at the top, and the *History* tab shows their number in red.
- Queue: the first row no longer shifts to the right because it has no *Move to the top* button.

## 1.0.5

- **Damaged files:** before encoding, Shrinkarr reads 64 blocks of 1 MB spread over the file (a few seconds). A block of only zeros means the file was never fully downloaded or is damaged; the job then fails right away with *The source file is damaged* instead of failing the duration check after the whole encode. When the duration check fails anyway, the whole original is checked for empty blocks, so a small hole also gets that message.
- **Delete and search again:** for a damaged file, the History page has a button that deletes the file in Sonarr/Radarr, monitors the movie or episodes again and searches for a new copy.
- **Library filters:** with a mouse, the filter chips open a menu in the app's style (keyboard: arrows, Home/End, Enter, Esc). Touch screens keep the native picker.
- The app no longer starts twice in the browser (two polls and two routers, which could show the setup wizard again after setup).

## 1.0.4

- **Home Assistant:** an integration (install with HACS from this repository) with sensors for the savings, the queue, the kept originals and the GPU, a switch to pause the queue, buttons for *Start now* and deleting the kept originals, and a card in four variants (`full`, `compact`, `kept`, `gpu`) in Dutch or English. See the README.
- **API key** (Settings → Login): for Home Assistant and other tools. Send it in the `X-Api-Key` header (or as `?apikey=`); it also works with the login on. *New key* replaces it, and the old key stops working right away.
- **`GET /api/stats`:** the numbers of the Library card, the queue (with the running conversion), the kept originals (with when each one is deleted) and the GPU in one small call, for dashboards.

## 1.0.3

- **Keep originals:** Settings → Encoding shows how many originals are kept, how much space they take and when the next one is deleted, with the list of files (each with its own delete button) and a *Delete now* button for all of them.

## 1.0.2

- A file in a folder Shrinkarr can't write to (a read-only mount, or no permission) is skipped before encoding, instead of failing at the replace step after the whole encode. Such files are not queued, and the Library page warns about read-only root folders. (#6)
- When replacing fails, cleaning up no longer adds a second error to the log, and putting a kept original back can't be cut short. (#6)
- When no Plex library holds the folder of a replaced file (usually a missing or wrong path in Plex under Settings → Paths), the job message says so and a warning is logged, instead of skipping the Plex scan silently. (#7)
- The path check also shows where Plex sees each root folder, and whether a Plex library holds it. If not, it suggests a path in Plex from a library with the same folder name; the wizard asks before continuing without one. (#8)
- **Start now:** the queue page's "Waiting for the time window" banner has a *Start now* button that ignores the window this once, until the queue is empty. Automatic jobs keep their own window. (#14)
- **DTS to E-AC3** (Settings → Encoding, off by default): DTS tracks become E-AC3 (1024 kbit/s for 5.1, 320 kbit/s for stereo; 6.1 and 7.1 are downmixed to 5.1), for TVs and Plex apps that can't play DTS and get it transcoded, often to stereo AAC. Files whose video is already HEVC/AV1 get an audio-only conversion: the video is copied, it takes a minute or two, and the minimum savings don't apply. Track titles keep their language ("7.1 DTS-X English" → "5.1 E-AC3 English"). New Library filter: *With DTS audio*. (#10)
- **Audio languages** (Settings → Encoding, off by default): when a file is converted anyway, audio tracks outside the languages to keep (picked from a list, e.g. English and Dutch) are left out, as are tracks with a drop word in the title (e.g. `Commentary`, or `Flemish` for a regional variant with the same language code). A wanted language that would end up without a track keeps its drop-word tracks, then the tracks without a language; a file never loses all its audio. If the default track is left out, the first kept track becomes the default. The verify step checks the languages of the output. (#12)

## 1.0.1

- **Keep originals** (Settings → Encoding): keep a replaced original for 1–30 days, so a conversion can be undone from the History page. The original is moved (not copied) to a hidden `.shrinkarr-originals` folder in the root folder and deleted when its time is up. Off by default. (#4)
- **Versions:** `install.sh` and `shrinkarr-update` install the newest release by default; `shrinkarr-update v1.0.0` installs a given release and `shrinkarr-update main` the newest, untested state. (#3)
- `pct exec <ctid> -- shrinkarr-update` works: the command is also in `/usr/bin`. (#1)
- `proxmox.sh`: more than one media folder. Pick the sub-folders of a parent folder (or set `MEDIA_PATHS="a|b"`); each is mounted at `/data/<folder name>`, folders with a space or comma in the name too. (#5)
- `proxmox.sh`: a media folder owned by a host id in 100000–165535 (for example a bindfs overlay) now works; the service user gets the matching id inside the container. (#2)

## 1.0.0

First release.
