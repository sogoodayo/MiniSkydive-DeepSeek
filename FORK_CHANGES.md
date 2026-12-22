# Fork changes

MiniSkydive-DeepSeek is an unofficial fork of [MiG-NJU/MiniSkydive](https://github.com/MiG-NJU/MiniSkydive).
It is not affiliated with or endorsed by the original authors. The fork is licensed under
Apache-2.0 (see [LICENSE](LICENSE)).

Modifications by **sogoodayo**, 2026-12-21, plus the Gitee iteration imported on 2026-12-22
(see the section below):

## DeepSeek official API support

- `src/skydive_agent/llm/client.py` — for official `api.deepseek.com` endpoints, fast actions
  send `thinking: {"type": "disabled"}` and reflection sends `thinking: {"type": "enabled"}`
  with top-level `reasoning_effort`; the self-hosted `chat_template_kwargs` path is left
  unchanged for other DeepSeek-compatible servers.
- Verified against `deepseek-flash` (vision input) at `https://api.deepseek.com/v1`.
- Example configuration (do not commit your key):

  ```dotenv
  SKYDIVE_API_BASE_URL="https://api.deepseek.com/v1"
  SKYDIVE_MODEL="deepseek-flash"
  SKYDIVE_API_TOKEN="sk-..."
  ```

## Reply/UI language switch

- Backend config: `reply_language` (`en` / `zh`; empty = follow user) via `config.toml`,
  `SKYDIVE_REPLY_LANGUAGE`, or `POST /v1/config`.
- System prompt rule in `src/skydive_agent/agent/prompts.py`; live switching via
  `src/skydive_agent/agent/runtime.py`, `src/skydive_agent/context/memory.py`, and
  `src/skydive_agent/api/server.py`.
- Windows floating bar: `windows/miniskydive_win.py` adds an English / 简体中文 language
  selector in settings (controls the interface and replies), localizes the settings dialog
  and floating-bar labels, and persists `ui_language` in `settings.json`.
- macOS and Android UIs are not localized in this fork; the backend config field is
  platform-independent.

## Persistent text replies in the Windows bar

- `windows/miniskydive_win.py` shows `say` replies in a reply row inside the floating bar
  for 30 seconds (in addition to the overlay caption), so replies remain visible in
  remote-desktop/screen-recording views too.

## Windows launcher fixes and assets

- `windows/install_windows.bat`, `windows/start_windows.bat`, `windows/build_exe.bat` —
  fixed `echo ==>` lines that `cmd` treated as output redirection and that created stray
  files in the working directory.
- `assets/MiniSkydive.ico` — Windows icon derived from the existing project logo, used by
  `windows/build_exe.bat`.
- `config.toml` — added `reply_language = "en"` under `[agent]`.

## Gitee iteration (2026-12-22, by 努力奋斗)

Imported from the Gitee iteration commit `4a3cc1a` and synced to GitHub only:

- `windows/miniskydive_win.py` — added a **Streaming / Screen Recording** setting
  (`overlay_capture_visible`) that keeps the full-screen caption/ink/virtual-cursor overlay
  visible to screen-capture tools (`WDA_NONE` instead of `WDA_EXCLUDEFROMCAPTURE`); localized
  (en/zh), persisted in `settings.json`, applies immediately.
- `windows/start_windows_admin.bat` — new launcher that restarts MiniSkydive elevated via UAC
  so simulated input can reach elevated windows (UIPI).
- `src/skydive_agent/api/skydive_session.py` — pass `label="background_observe"` by keyword to
  `HistoryStore.save_frame` (fixes a `TypeError` that killed the WebSocket session during idle
  screen-watch archiving).
- `src/skydive_agent/agent/runtime.py` — fall back to the exception type name when an exception
  has an empty message.
- `src/skydive_agent/actions/windows_executor.py` — explicit Win32 ctypes prototypes so 64-bit
  HANDLEs are not truncated during process-integrity/UIPI detection.

## Windows drag handle (2026-12-22)

- `windows/miniskydive_win.py` — added a dedicated drag-handle area at the left of the main
  floating bar, marked with a grip icon (`⠿`) and a move cursor. Dragging the handle moves the
  bar; hovering highlights it. The existing dot/status/bar drag areas remain available.

## Windows settings tabs & conversation display (2026-12-22)

- `windows/miniskydive_win.py` — reorganized the settings dialog into tabs: **API & Model**,
  **Speech**, **Control**, **Interface**, and **Conversation** (localized en/zh).
- The new **Conversation** tab controls where assistant replies appear: in the main floating
  bar (the existing reply row) or in a separate conversation dialog.
- The separate dialog can be moved by dragging and resized from its bottom-right corner or
  edges, and hidden with its × control. It supports configurable text color, background color
  (solid or transparent), font size, and text outline color/width via color pickers and numeric
  fields; the settings apply immediately and are persisted in `settings.json` together with the
  dialog position/size. Transparent mode keeps small opaque grip/close/resize patches so the
  dialog remains movable and resizable.
- Selecting **Separate dialog** in the settings immediately shows a draggable sample dialog
  labeled `独立对话框` / `Separate dialog`, so its position and size can be chosen before
  saving. Selecting **In main bar** hides the sample; closing the settings without saving
  restores the previous state, while saving keeps the sample text when there is no reply yet.
- Assistant replies and live microphone transcriptions are no longer drawn in the temporary
  full-screen caption box (the blue-bordered box). Replies appear only in the chosen
  main-bar reply row or the separate dialog. Explicit ink `label`/`caption` annotations and
  the other overlay features remain unchanged.
- The separate dialog's corner controls (drag/close/resize) and their transparent-mode
  opaque hit patches are hidden until the pointer is over the dialog (or an active drag is
  in progress), then shown on hover; the dialog text itself remains visible.
- The settings dialog is now built and measured while withdrawn and shown once fully laid
  out. This removes the repeated visible reflow/Tk layout passes on open and substantially
  reduces the perceived opening lag (about 1.0–1.5 s down to roughly 0.35–0.55 s on the
  development machine; the local `/v1/config` and `/v1/device` GETs were only a few ms).
- All settings are local to the Windows client; overlay ink, the virtual cursor and explicit
  label/caption annotations remain unchanged.

## Not included / local-only

- `.env.local` (contains the maintainer's API key), `runs/`, `.venv/`, local logs and cache
  are excluded and not committed.
- The machine-specific `start_skydive_local.bat` and desktop launcher are not part of this
  repository.

Modified source files carry a dated notice in their header per Apache-2.0 §4(b).
