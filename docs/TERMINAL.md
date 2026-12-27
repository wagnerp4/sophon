# Terminal UI & deployment options
Scores: **5** = strong, **3** = adequate, **1** = weak. **Rank** = overall fit for sophon chat + eval (lower is better).
| Rank | Option | Category | Cross-platform | Chat UX | Eval / CI | Custom UI | Testability | Async / streaming | Deps weight | Torch / HF ship | Standalone deploy | Startup | Ecosystem | Scrollback | Multiline | Markdown out | Sophon diff |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Rich + prompt_toolkit | TUI | 5 | 4 | 5 | 4 | 4 | 4 | 4 | 5 | 2 | 5 | 5 | 4 | 5 | 4 | 5 |
| 2 | Textual | TUI | 5 | 5 | 3 | 5 | 5 | 5 | 3 | 5 | 2 | 4 | 5 | 3 | 4 | 4 | 3 |
| 3 | pip / uv + pipx (entry points) | Deploy | 5 | 1 | 5 | 1 | 5 | 5 | 5 | 5 | 3 | 5 | 5 | 5 | 5 | 1 | 5 |
| 4 | Rich alone | TUI | 5 | 3 | 4 | 3 | 3 | 5 | 5 | 5 | 2 | 5 | 5 | 4 | 2 | 5 | 5 |
| 5 | prompt_toolkit alone | TUI | 5 | 4 | 5 | 3 | 5 | 4 | 5 | 5 | 2 | 5 | 4 | 4 | 5 | 2 | 4 |
| 6 | PyPiTUI | TUI | 4 | 4 | 3 | 4 | 2 | 3 | 4 | 5 | 2 | 4 | 2 | 5 | 4 | 3 | 3 |
| 7 | Hatch / PyPI package | Deploy | 5 | 1 | 5 | 1 | 5 | 5 | 5 | 5 | 3 | 5 | 5 | 5 | 5 | 1 | 5 |
| 8 | PyInstaller (--onedir) | Deploy | 4 | 1 | 4 | 1 | 3 | 5 | 2 | 2 | 5 | 2 | 4 | 5 | 5 | 1 | 4 |
| 9 | PyRatatui | TUI | 4 | 4 | 3 | 5 | 3 | 5 | 2 | 4 | 2 | 4 | 3 | 3 | 3 | 3 | 2 |
| 10 | blessed | TUI | 5 | 3 | 4 | 4 | 2 | 3 | 4 | 5 | 2 | 5 | 3 | 4 | 3 | 2 | 2 |
| 11 | cx_Freeze | Deploy | 4 | 1 | 4 | 1 | 3 | 5 | 2 | 2 | 4 | 3 | 3 | 5 | 5 | 1 | 3 |
| 12 | PyTermGUI | TUI | 4 | 3 | 3 | 4 | 2 | 3 | 4 | 5 | 2 | 4 | 3 | 3 | 3 | 3 | 2 |
| 13 | Nuitka | Deploy | 3 | 1 | 4 | 1 | 3 | 5 | 2 | 2 | 4 | 4 | 3 | 5 | 5 | 1 | 3 |
| 14 | urwid | TUI | 5 | 3 | 3 | 3 | 3 | 3 | 4 | 5 | 2 | 4 | 3 | 3 | 3 | 2 | 2 |
| 15 | py_cui | TUI | 4 | 3 | 3 | 3 | 2 | 2 | 4 | 5 | 2 | 4 | 2 | 3 | 3 | 2 | 2 |
| 16 | Briefcase | Deploy | 4 | 1 | 3 | 1 | 3 | 5 | 1 | 1 | 5 | 2 | 4 | 5 | 5 | 1 | 3 |
| 17 | Plain input / print (current) | TUI | 5 | 2 | 5 | 1 | 4 | 3 | 5 | 5 | 2 | 5 | 5 | 5 | 3 | 1 | 5 |
| 18 | New-terminal launcher only (wt, gnome-terminal, …) | Deploy | 4 | 1 | 5 | 1 | 5 | 5 | 5 | 5 | 1 | 5 | 5 | 5 | 5 | 1 | 5 |
**Legend:** Chat UX = interactive chat quality. Eval / CI = headless benchmark and scripting. Custom UI = panels, themes, layouts. Deps weight = install size and complexity (5 = light). Torch / HF ship = packaging torch/transformers stacks. Standalone deploy = runnable without preinstalled Python/venv. Sophon diff = ease of integrating into current `chat.py` / Click CLI.

## Inline terminal (`--interface inline`)

`sophon-cli chat --interface inline` runs the chat in the normal terminal scrollback. It does not take over the screen, and it does not replace the Textual app or the REPL. Each tool call, approval and run end is one line, and the lines stay in the scrollback when the run ends. The web app's Terminal view is meant to match it.

```text
sophon  ~/projects/sophon  feat/task-write-file
local nemotron-4b   sandbox workspace-write   context ████░░░░░░ 13.2k/32k   spend $0.00

> add a symlink escape test for write_file and run the policy tests

  ✓ read     src/eval/agent/tools.py                                  0.2s
  ✓ wrote    tests/test_write_policy.py                            +18 lines
  ● run      uv run pytest tests/test_write_policy.py -q             12.4s
    │ tests/test_write_policy.py ......F.
    │ FAILED test_symlink_escape - AssertionError
    └ exit 1 · full output in .sophon/tool-output/0042.txt
  ! refused  touch notes.txt
    │ sandbox: new files in the project root are off (root_create: strict).
    │ Write into an existing folder, or overwrite an existing file.
  ? allow    git commit -m "test: symlink escape for write_file"
    changes repository history · stays in the project · undo: git reset
    [1] once   [2] always this exact command   [3] no   [e] edit
  ● thinking  round 5 of 30 · 01:42 · esc or ctrl+c to stop
```

Every tool call is in one state, shown by its glyph and its word together (not by colour alone):

| State | ASCII glyph | Word | Meaning |
| --- | --- | --- | --- |
| queued | `o` | `queued` | the model asked for the call; it has not started |
| running | `*` | the verb (`run`, `read`) | still going; the elapsed time updates in place |
| done | `+` | the verb (`read`, `wrote`) | returned a result |
| failed | `x` | `failed` | ran and returned an error; the exit code is on the tail line |
| refused | `!` | `refused` | a sandbox or policy rule stopped it before it ran; the refusal line says why |

Each run ends with exactly one status line: `done`, `unverified`, `truncated`, `timeout`, `max rounds`, `stopped` or `error`, with a one-line reason and the totals (files changed, time, tokens) on the line below. The words come from the same status as the headless `RunReport`.

Colours follow the design: blue for running and the prompt, light blue for done, silver for secondary text, and amber only for what needs attention (an approval, a refusal, a failure, a run that did not finish as done). The terminal's own background is kept. The view uses 24-bit colour where the terminal says so (`COLORTERM=truecolor`, or Windows Terminal), 256 colours for `TERM=*256color`, and the basic 16 otherwise. A non-empty `NO_COLOR` turns colour off. Windows consoles get VT processing turned on at start; a console that refuses it gets plain text.

Glyphs are Unicode when the output encoding is UTF-8, and ASCII otherwise. The view is written for 80 columns and never draws a line wider than 79.

An approval shows the whole command, over as many rows as it needs: `↪` left of a row marks one that only goes on, and a row without it is a new line of the command. Characters that could disguise it are written out (`\u202e`), and long blank stretches are named (`[300 blank characters]`). A command over 16 000 characters is cut in the events, so it can only be declined.

Approvals use the same registry and risk levels as the Textual app. Answer on the line:

- `1`: allow once.
- `2`: always allow this exact command. Offered only at the lower risk level; at the higher risk level the line says the call leaves the sandbox or cannot be undone, and `2` is not accepted: the prompt says so and asks again.
- `3`: no.
- `e`: edit. Not in the terminal view yet; the call is declined and the view says so.

A key pressed in the first 0.7 seconds after the prompt opens is ignored, as in the Textual prompt. Without a terminal (a pipe, or stdin that is not a TTY) the view writes plain lines with no live updates, and every approval is denied, as before.

To stop a turn, press Esc or Ctrl+C once. The turn stops the way the Textual app's Esc does: the tool loop ends before its next tool call and keeps what it has. Until the run's status line the live block shows `■ stopping…`. A reply that is already being generated finishes first, so a long model wait can take a while to end. Press Ctrl+C again to stop at once; that raises the interrupt, and the run ends as `stopped`.

Esc and Ctrl+C are read on a POSIX terminal only. While a turn runs, the terminal is in cbreak mode with signals off, so typed text is discarded and does not reach the next prompt. Approval prompts take the terminal back for their line. On Windows, and when stdin is not a terminal, Ctrl+C alone stops the turn at once, with no stopping line.

The prompt does not take typing while a turn runs; type the next message after the status line.

The view reads the same schema-3 events as the event log (see [event log](reference/event-log.md)). It does not need `SOPHON_EVENT_LOG` on: with the log off, the view still gets the events. On WSL, `--linux` keeps the view in the current terminal; the default may hand the chat to the Windows CLI.

The renderer is plain ANSI with no new dependency. The event-to-line model (`src/cli/inline_model.py`) has no terminal code, so a second front end can reuse it.

## Current Textual Host

`sophon-cli chat --tui --interface textual --preset llama2_7b_chat` opens a desktop terminal and starts a Textual app with three modes (cycle with `Ctrl+H`):

- **Dashboard** (`Ctrl+D`): idle tiles (host, weather, markets, …).
- **Editor** (`Ctrl+E`): project tree for `.py` / `.md` / `.svg` / `.stl` / `.csv` / `.tsv` / `.jsonl` / `.xlsx` / `.ipynb` / `.pdf` / `.png` / `.jpg` / `.webp`. View menu or `Ctrl+Shift+T` cycles Project / Obsidian vault (`SOPHON_VAULT_PATH`) / Zotero / Drive / Bookmarks (when configured) without changing the terminal cwd. View → Disk trees expands a submenu of readable volume roots (`C:\`, `H:\`, …). View → Google accounts connects Gmail/Drive OAuth. File → Search Mail… / Web Search…. Python is full-width. Markdown, SVG, STL, tables, notebooks, PDFs, and images use **source | preview**. STL orbits with arrows or drag. Tables use a DataTable (xlsx is preview-only). Notebooks render stored cells and outputs, with no kernel. PDFs default to extracted page text (PgUp/PgDn). Preview → View → Page raster draws the current page only (Sixel/Kitty when the terminal supports it, otherwise Unicode blocks). Images use the same raster path. Samples live in `data/assets/preview/`. The lower **Terminal** tab runs one PowerShell (Windows) or shell command at a time. `Ctrl+S` saves, `Ctrl+R` refreshes the tree.
- **Chat** (`Ctrl+G`): full-width transcript, status bar, and prompt. `/models` or `Ctrl+M` opens the model picker. With LM Studio, env-enabled tools (speak / Obsidian vault / Zotero / Google mail-Drive-bookmarks-web / local shell) are available together (`/tools`, `/google-status`). Eval and corpus rebuild run here (`/eval`, `/rag-index`).

The model selected by `--preset` preloads in the background while Home is visible. Load and download progress is routed through the status bar/session log so terminal progress bars do not render behind the Textual UI.

Long-term host constraints (any OS, no CSI hang on Windows): [VISION.md](VISION.md), [direction/os-and-deploy.md](direction/os-and-deploy.md).

Use `--chat-first` to keep the old chat-first startup behavior.

If Windows Terminal reports profile settings errors (`0x80070002` / file not found), the profile still points at a missing `.exe`. If it reports `0x8007010b` / `Could not access starting directory`, the deploy folder itself is gone. From the WSL checkout:

```bash
sophon-cli deploy-windows --sync-venv
```

That recreates `C:\Software\Python\NLP\Personal\sophon` if needed, then rewrites the **sophon** profile to Store PowerShell (`%LOCALAPPDATA%\Microsoft\WindowsApps\pwsh.exe`) running `scripts\start-sophon-chat.ps1 -Foreground`. Profile only (folder must already exist):

```bash
sophon-cli tui-profiles install
sophon-cli deploy-windows --profile-only
```