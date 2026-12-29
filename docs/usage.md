<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# User guide

This guide covers the settings and commands you may want after the first run.
For the shortest path from install to dictation, see the [README](../README.md).
If overlay backend imports fail, reinstall using the README installation method.
If spectrum calibration reports "room noise changed during calibration; keep the
room quiet and retry", repeat it in a quiet room.

## Configure a different workflow

Run the setup wizard to review the hotkey, audio, ASR, feedback, and refine settings:

```sh
stenographer setup
```

For common settings only, use `stenographer setup --quick`. The wizard can
check the microphone, clipboard, model, and input permissions, and offers the
separate ASR model download. Nothing is downloaded until you
choose it. Use hub Settings or the configuration file for the remaining settings.
Spectrum calibration records only the quiet room, and both wizards skip it and
keep the current floor when the overlay is off.

## Build the speech model

Dictation, Record, and file jobs use Underdog Bark 3.0 Pro by Conway Research. It
runs as int8 ONNX through sherpa-onnx, on the CPU only. Stenographer does not
host the model; you build it once on your machine:

```sh
sudo apt install python3-venv     # once on each machine
stenographer model download --asr
```

The command checks that `python3 -m venv` works and that 10 GiB of disk is
free before it uses the network. It then makes a temporary venv, installs the
pinned converter packages, downloads the pinned source weights (about 1.6 GB
with the packages), and checks each sha256. It converts the model to int8 ONNX,
checks the output sha256, installs it, and deletes the venv and the source
weights. The conversion
needs about 10.2 GiB of RAM; a machine with less RAM can run out of memory.
On the test machine the whole command took about 2 minutes. The installed
model uses about 653 MiB. A model that is already installed is not built
again. `stenographer doctor` warns when `python3 -m venv` would fail.

The ASR setting is `idle_unload_seconds` in `[stenographer.asr]`; the speech
worker uses the physical CPU cores, at most 8. Speech-model settings from earlier releases may stay in
your config file. Stenographer ignores them and saves keep them unchanged; you
can delete them by hand. The speech model keeps fillers such as "um" in every
mode; [refine](refine.md) removes them from dictations of 10 or more words. Earlier releases had an energy gate,
`audio.min_speech_rms`. It is ignored now, and saves keep the line. The voice
detector decides whether a dictation holds speech: with speech, the whole
recording is transcribed; without speech, nothing is. For live capture,
see [Record live audio](hub.md#record).

The default configuration file is:

```text
~/.config/stenographer/config.toml
```

Set `STENOGRAPHER_CONFIG` to use a different file. Otherwise, when
`XDG_CONFIG_HOME` is set, the file is
`$XDG_CONFIG_HOME/stenographer/config.toml`.

For example, use toggle mode, keep Escape as the cancel key, and hide the
lifecycle pill:

```toml
[stenographer.hotkey]
binding = "KEY_RIGHTCTRL"          # Agent profile
general_binding = "KEY_RIGHTALT"  # General profile
mode = "toggle"              # hybrid, hold, or toggle
cancel_binding = "KEY_ESC"  # "" disables cancellation

[stenographer.feedback]
overlay = false
```

On Hyprland, the pill opens centered 32 px below the mouse pointer, on the
monitor under the pointer. It slides as needed to stay fully on that monitor, and
it stays still until it hides. On X11 and other Wayland compositors, or if the
pointer position is not available, it opens at the bottom center of the screen.

Hybrid mode is the default for both profile bindings. Right Ctrl selects Agent;
Right Alt selects General. Tap either to latch a recording, or hold it while
speaking and release to stop. In hold mode only the held press records; in
toggle mode press once to start and again to stop. Agent, General, and cancel
chords cannot be equal or subsets of one another.

Save changes through the CLI when possible: comments and settings the CLI does
not know about are preserved. Restart the service after saving:

```sh
systemctl --user restart stenographer.service
```

`stenographer setup --default` writes annotated defaults without prompting and
backs up the previous configuration first.

## Cancel a dictation

Press Escape while recording or while the result is being delivered. The audio
and transcript are discarded, and nothing is pasted. The focused application
still receives the Escape keypress. If cancellation happens during ASR decode,
the run finishes at the next decode boundary, but the result is still discarded.
If Agent's unrefined transcript is being copied when you cancel, the rewrite is
not copied, and your previous clipboard item comes back.

The formatter capitalizes the pronoun `i`, including when surrounded by punctuation.

Invalid binding errors identify the affected `hotkey` setting.

Set `cancel_binding = ""` to disable this behavior, or choose another evdev
`KEY_*` name for the binding.

## Keep your clipboard

By default, when clipboard capture and restoration are available, the daemon
puts your previous clipboard item back after each paste. It saves
the clipboard before it copies the transcript, pastes, plays the delivered
sound, waits half a second, and then writes the saved item back. If you
copied something else during the wait, your newer item stays and the saved item
is dropped. If delivery stops before the paste, the saved item comes back
without the wait. The primary selection keeps the transcript. The saved item is held in memory only
until it is restored, and it is never logged.

When Agent changes the text and `copy_original` is enabled, the app attempts
to copy the original immediately before the rewritten text. This copy is best
effort. A clipboard history manager can therefore list the original, then the
rewrite, and then your previous item again. General never copies the original.

```toml
[stenographer.delivery]
copy_original = true      # Agent only
restore_clipboard = true
```

Limits:

- Only one type of the saved item comes back, preferring plain text. A copied
  file, or an image offered together with HTML, returns as its plain-text or
  first offered type only.
- An item that a password manager marks as secret is not saved. The
  transcript stays on the clipboard instead.
- The daemon stays busy for half a second after each paste. A hotkey press
  in that window is ignored. Escape no longer cancels, because the text is
  already pasted.
- A later copy of exactly the transcript text looks like the transcript, so the
  saved item replaces it.
- An application that reads the paste more than half a second late gets your
  previous item.
- Saving waits at most one second and keeps at most 64 MiB. A slower or larger
  item is not restored.
- Restoring needs `wl-paste` from `wl-clipboard` (or `xclip` under XWayland).
  Without it the daemon still runs and leaves the transcript on the clipboard;
  `stenographer doctor` reports this on its `clipboard restore` line.

## Choose sound feedback

List or preview the bundled packs without changing the selection:

```sh
stenographer sounds --list
stenographer sounds --preview warm-desk
```

When the volume is zero, a preview says so and plays at volume 0.6
without changing the setting.

Select a pack for the daemon:

```sh
stenographer sounds soft-electronic
```

The bundled packs are `legacy`, `warm-desk`, `soft-electronic`, and
`minimal-ui`. A custom pack lives under
`sounds/<pack>/` in the active configuration directory (by default,
`~/.config/stenographer/sounds/<pack>/`) and must contain these four files:

```text
record_start.wav
record_stop.wav
delivered.wav
error.wav
```

Each file must be a readable, nonempty, uncompressed PCM WAV shorter than 300
ms. Restart the service after selecting or editing a custom pack. An incomplete
or invalid pack is ignored as a unit.

## View or remove statistics

Statistics are local numeric records. Summary, export, and date-range deletion
default to hotkey records; use `--source all` to include file records. Collection
health covers all runs, regardless of filters, and reports when no runs have been
recorded. View
totals or export them:

```sh
stenographer stats --source all
stenographer stats export --source all --format json
stenographer stats export --source all --format csv --output stats.csv
```

Preview a date-range deletion, then confirm it with `--yes`:

```sh
stenographer stats delete --source all --since 2026-09-01 --until 2026-09-07
stenographer stats delete --source all --since 2026-09-01 --until 2026-09-07 --yes
```

Preview removal of all sources with `stenographer stats reset`; filters are
rejected, so use `stats delete` for filtered deletion. Export-only options
`--format` and `--output` are rejected for other actions; file exports confirm
their destination. Add `--yes` to
confirm. No audio, transcript, or prompt text is retained in these
records. Disable collection with:

```toml
[stenographer.analytics]
enabled = false
```

While collection is on, it also samples local resource use during utterances.
Collection is asynchronous, so an application crash
can lose measurements that have not been committed yet.

## Understand privacy and network access

The model runs locally. Audio, transcripts, configuration, and device or model
names stay on the machine by default; a configured remote refine host receives
transcripts. Logs contain timings and counts, never audio or
transcript text. The lifecycle pill does not receive raw audio or transcript
text. The hub Record screen saves the audio and transcript that you record only
in a private session folder; see [saved session files and
privacy](hub.md#saved-session-files-and-privacy).

The dictation daemon makes one kind of network request: the
[refine](refine.md) stage. It is the one setting that sends transcript text
anywhere. It is on by default, and its default host is loopback, so the text
stays on the machine; pointing `[stenographer.refine] host` at another machine
sends transcripts to it over the network.

The hub sends transcript text to the same refine host for one more reason: when
refine is on, it asks the refine model for a title of each recording that it
saves and each file job that finishes, and `g` in the Library asks for one
session. See [titles](hub.md#titles).

Each time the hub of a release build, or of a source build with a release
tag in its history, opens, it also asks GitHub for the newest release tag. The
request carries no text, audio, or settings, and it downloads nothing. See [new
releases](hub.md#new-releases). The dictation daemon never makes this request.

It cleans filler words and self-corrections out of each transcript through a
local Ollama model. The default is `gemma4:e2b`, about a 7.2 GB download;
Model reasoning is always disabled. See
[docs/refine.md](refine.md) for the whole feature.

## Open the terminal hub

Run `stenographer` with no arguments in a terminal to open the hub. If stdin
or stdout is not a terminal, the command prints help. See the [hub guide](hub.md)
for recording, transcribing files, and separating speakers.

The voice-activity and speaker models ship with the app. Build the ASR model with
`stenographer model download --asr`.

## Troubleshoot a running service

Start with the capability report:

```sh
stenographer doctor
```

Inspect service state and logs:

```sh
systemctl --user status stenographer.service --no-pager
journalctl --user -u stenographer.service -f
```

Common fixes:

- If the model is missing, run `stenographer model download --asr`.
- If `doctor` reports the microphone as missing because `pw-record` or `pactl`
  is not installed, install PipeWire's tools (on Ubuntu: `pipewire-bin` and
  `pulseaudio-utils`).
- If the keyboard is unavailable, check read access to `/dev/input/event*` and
  write access to `/dev/uinput`; `doctor` reports the required groups/rules.
- If delivery fails under Wayland, install `wl-copy` from `wl-clipboard`.
  `xclip` with XWayland is supported where Wayland data control is unavailable.
- If your previous clipboard item does not come back, install `wl-paste` from
  `wl-clipboard`; see
  [Keep your clipboard](#keep-your-clipboard).
- If a setting change has no effect, restart the user service.
- Sound cues and desktop error notifications are optional; missing players do
  not stop dictation.

For command-specific options, run `stenographer COMMAND --help`.

## Improve microphone capture

Start by checking which inputs Stenographer can see:

```sh
stenographer devices
```

It lists the PipeWire sources that can record, one per line: the source name,
then its description; `*` marks the default source. Monitors of outputs are not
listed. Save a source name as `audio.input_device` (setup, or the Microphone row of
the hub Settings), or leave it empty to follow the default microphone. The
values `pipewire`, `default`, and `pulse` also mean the default microphone. A
number is a device index from an older version: it also means the default
microphone, and `doctor` warns until you pick the microphone again. A named
source that is gone makes dictation fail with the microphone error; it never
records another microphone instead.

Stenographer records through a `pw-record` child process. Dictation starts it
at the key press and stops it when the dictation ends, so no microphone stays
open between dictations. If it cannot start, or stops during a dictation, the
dictation ends with the microphone error.

Select the intended microphone in your audio settings or configuration. Keep a
headset or close microphone about 10–20 cm from your mouth, point it toward (but
slightly to the side of) your mouth, and avoid touching the desk or cable. Speak
normally while adjusting the input level: louder is not always better. Raise it
until ordinary speech is clear, then check a louder word for clipping or harsh
distortion. If words disappear only when you speak quietly, compare a modest
level increase; if background noise rises with it, move the microphone closer
instead of adding more gain.

Temporarily compare operating-system noise suppression, automatic gain control,
echo cancellation, and beamforming one at a time. A wired headset often gives a
cleaner signal than a distant array. Restore your original setting if a change
does not improve repeated, matched samples. The value shown by a mixer is not
enough to diagnose gain: the captured speech level and clipping must be checked.

### What normalization does

Digital RMS normalization rescales a recording so its measured speech energy
approaches a target level such as `-24 dBFS`. It can make consistently quiet
audio easier for a recognizer to use, but it cannot reconstruct a consonant that
the microphone never captured. It can also amplify background noise and expose
clipping or distortion. In the project's public-audio evaluation it improved
development clips but regressed the held-out clips, so it is not enabled by
default. Fix microphone placement and capture level first.

The voice detector raises the level of the audio that it hears, so it finds
quiet speech. The recognizer, saved recordings and the meters get the original
level.

When startup cannot meet required capabilities, it shows their labels and fixes.
Doctor distinguishes absent logs from logs it cannot inspect. If the sound-pack
menu finds no valid packs, restore bundled assets or install a valid custom pack.
