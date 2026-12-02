# SOP Recorder

A Windows desktop tool that records what you do and turns it into a step-by-step SOP.
It works like IT Glue's "SOP Generator for Desktop", but saves to a local folder instead of IT Glue.

## Run it

Double-click `run.cmd`. The first run creates a `.venv` and installs the dependencies (about a minute).
You need Python 3.10 or newer from python.org.

To build a standalone `SOPRecorder.exe` that doesn't need Python, run `build.ps1` (uses PyInstaller).

## Record

1. Enter a title and choose what to capture:
   - **Screen under the mouse**: screenshots the monitor where each click happens.
   - **All screens**: one image across every monitor.
   - **Window: …**: only records clicks and keys in that app, and crops screenshots to its window.
     Pop-ups and dialogs from the same app are included.
2. Click **Start Capture**. A small record bar appears at the top of the screen.
   The bar is hidden from screenshots, and clicks on it are ignored.
3. Work through the task. Each step gets a screenshot:
   - **Mouse clicks** (left, right, double): marked with a red click circle. The step text names
     the button or field you clicked, read from Windows UI Automation, for example
     "Click the **Save** button".
   - **Shortcuts and command keys** (Ctrl/Alt/Win combinations, Enter, Esc, Delete, F1–F12).
   - **Typing** becomes one step per field: "Type in the **Search** field". Turn on
     *Include typed text* to record what was typed. Password fields always show as
     "Enter the password", whatever the setting.
4. Use the bar or hotkeys:

   | Action | Bar button | Hotkey |
   |---|---|---|
   | Pause / resume | Pause | Ctrl+Alt+P |
   | Screenshot without a click | Screenshot | Ctrl+Alt+S |
   | Stop and open the editor | Finish | Ctrl+Alt+F |
   | Throw the recording away | Discard | none |

## Edit

**Finish** opens the editor in an Edge app window.

- **Left panel**: drag steps to reorder them. The × deletes a step.
- **Description**: edit the step text. Use `**double asterisks**` for bold.
- **Tools**: Select/move (V), Box (R), Arrow (A), Text (T), Blur (B), Crop (C). Six colours.
  Delete removes the selected shape. Ctrl+Z undoes.
- **Click marker** (second toolbar row): show or hide it, and pick its shape (Circle, Ring, Dot,
  Square, Mouse pointer), colour and size (50–300%). **Apply style to all steps** copies the
  current step's marker style to every step. To move it, drag it with the Select tool, or click
  it and use the arrow keys (Shift = 10 px). With the marker selected, a colour swatch recolours
  it and Delete hides it. Markers and shapes are sized from the monitor's display scaling at
  capture time, so they match the UI at any resolution.
- **Zoom**: −, Fit, 100%, +, or Ctrl+mouse wheel. Hold Space and drag to pan.
- **Save** (Ctrl+S). Blur is permanent once saved: the blurred pixels replace the original
  screenshot on disk. Deleting a step deletes its screenshot.

## Export

Click **Export…**, choose a folder, and pick one or more formats:

- **PDF**: printed with Microsoft Edge in headless mode.
- **HTML**: one file with the images embedded. Easy to paste into a wiki or KB.
- **Markdown**: a `.md` file plus an `images` folder. Works in Obsidian.

Existing files are never overwritten. A new export gets a name like `Title (2).pdf`.

## Where things live

- App: wherever you put this folder.
- Recordings: `%LOCALAPPDATA%\SOPRecorder\sessions\<date-time>\` (screenshots + `session.json`).
  Reopen or delete them from **Recent SOPs** in the launcher.
- Log: `%LOCALAPPDATA%\SOPRecorder\sop-recorder.log`.

## Privacy and security

- Nothing leaves the PC. The editor runs on `127.0.0.1` on a random port. It needs a random
  per-launch token and rejects other hosts and origins.
- There is **no automatic redaction**. Review every screenshot and blur anything sensitive before you export.
- Typed text is off by default. Password fields are detected with UI Automation (`IsPassword`).
  Terminals, RDP windows and some web apps don't report password fields this way, so typed
  text from them would be recorded in full. Pause before typing secrets.

## Limits

- Windows 10 (2004+) or 11. The record bar can only hide itself from screenshots on 2004 or later.
- Display scaling is handled (the app is per-monitor DPI-aware). Very large or mixed-DPI
  setups give big screenshots, so use Crop or window mode.
- Clicks inside elevated (admin) windows aren't seen unless SOP Recorder is also run as admin.
  This is a Windows hook restriction.
- Step text uses whatever name the app exposes to UI Automation. Some custom-drawn apps expose
  nothing, and the step then reads "Click in the **Window title** window". Edit it in the editor.

## Files

| File | Purpose |
|---|---|
| `sop_recorder/app.py` | Launcher window, record bar, hotkeys |
| `sop_recorder/recorder.py` | Mouse/keyboard hooks, then capture, UIA naming, and PNG writing on separate threads |
| `sop_recorder/describe.py` | UI Automation lookups and step wording |
| `sop_recorder/winapi.py` | Win32 helpers (DPI, windows, capture exclusion) |
| `sop_recorder/session.py` | Recording storage and input sanitising |
| `sop_recorder/server.py` | Localhost editor API |
| `sop_recorder/editor.html` | Editor UI (no external libraries) |
| `sop_recorder/export.py` | PDF / HTML / Markdown output |
