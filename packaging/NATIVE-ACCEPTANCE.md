# Native build acceptance

The Linux CI artifact is a development build that is not accepted for release.
It contains the `stenographer` CLI/daemon and its existing helpers, with no
settings GUI or Qt. Automated CLI startup does not establish native dictation
acceptance.

Before release, record real installation/uninstallation, microphone, keyboard,
clipboard, service behavior, and helper crash isolation for each release target.
Verify toggle dictation (a press starts, a release does nothing, the next press
stops), including the maximum-duration
cap, and the pill's appearance, spectrum, loading animation, and disappearance.
On Hyprland, verify that the pill opens 32 px below the pointer on the monitor
under the pointer, including a rotated monitor, stays on that monitor at each
edge, and stays still until it hides. On X11 and other compositors, verify that
it opens at bottom center. On Hyprland, also verify the first pill show after a
daemon start: it opens under the pointer, not at bottom center.
Inspect daemon and helper logs for numeric diagnostics without transcript or
audio content. CI and sandbox checks never access the microphone; real-machine
microphone checks require explicit consent.

Before starting a release, run the integration suite on a real machine:

```sh
STENOGRAPHER_INTEGRATION=1 .venv/bin/pytest
```

Development bundles are relocatable directories: copy the whole directory and
run its `stenographer` executable. Linux normal releases use `install.sh` from
the accompanying source distribution. `--headless` remains accepted by the
Linux build/install/reinstall scripts as a compatibility no-op. Removing the old
GUI preserves configuration, analytics history, models, and logs. Managed
backup/restore remains pending.
