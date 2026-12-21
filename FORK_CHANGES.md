# Fork changes

MiniSkydive-DeepSeek is an unofficial fork of [MiG-NJU/MiniSkydive](https://github.com/MiG-NJU/MiniSkydive).
It is not affiliated with or endorsed by the original authors. The fork is licensed under
Apache-2.0 (see [LICENSE](LICENSE)).

Modifications by **sogoodayo**, 2026-12-21:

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

## Not included / local-only

- `.env.local` (contains the maintainer's API key), `runs/`, `.venv/`, local logs and cache
  are excluded and not committed.
- The machine-specific `start_skydive_local.bat` and desktop launcher are not part of this
  repository.

Modified source files carry a dated notice in their header per Apache-2.0 §4(b).
