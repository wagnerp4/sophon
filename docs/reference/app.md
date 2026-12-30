# sophon app

`sophon-cli app` opens the chat app in its own native window, with no browser. It is the same workspace page that [`sophon-cli serve`](serve.md) serves, in a window: the same sessions, tools, sandbox and approvals. It starts the serve layer inside the app process, on a port that only this window uses, and stops it when the window closes. The design is in [direction/chat-app.md](../direction/chat-app.md).

It is for one person on one machine. The server listens on `127.0.0.1`, uses a token that is created for each run, and checks the Host, Origin and token on every request, the same as `serve`.

## Install the window support

The window uses the system's own web view, so the install is small. It is an optional extra:

```bash
uv sync --extra tui --extra app
```

Without the extra, `sophon-cli app` prints the install command and exits. Nothing else changes: `sophon-cli serve` still works without it.

What the extra installs, from pywebview's own installation guide:

| OS | Web view | Requirement |
| --- | --- | --- |
| macOS | WKWebView (built into macOS) | pywebview installs the PyObjC packages it needs. Nothing else. |
| Windows | WebView2 (Microsoft Edge's engine) | Windows 10 or 11 usually has the Evergreen WebView2 Runtime. pywebview installs `pythonnet`. |
| Linux | Qt WebEngine | The extra installs `pywebview[qt]`, which brings PyQt6 and PyQt6-WebEngine as wheels. No system packages are needed. |

On Linux, pywebview can also use GTK with WebKit2GTK (`pywebview[gtk]`, plus system packages such as `gir1.2-webkit2-4.1`). The extra chooses Qt because it installs from wheels; GTK is not tested here.

## Try it on macOS

These are the commands to run from the repo root. Python 3.11 and `uv` are needed; see [install.md](install.md).

```bash
uv sync --extra tui --extra app
uv run sophon-cli app
```

A window titled "Sophon" opens on the chat. Close it with Cmd+W or Cmd+Q to stop the server. The terminal prints nothing while the window is open. The token is never printed, and it never shows in an address bar.

To use a local model, name the backend and the model, as with `serve`:

```bash
# LM Studio: start its local server first (default http://127.0.0.1:1234/v1)
SOPHON_CHAT_BACKEND=lmstudio uv run sophon-cli app --model <model-id-from-LM-Studio>

# Ollama: start the Ollama app or `ollama serve` first (default http://127.0.0.1:11434)
SOPHON_CHAT_BACKEND=ollama uv run sophon-cli app --model <model-name>
```

Options that `app` does not know are chat options, the same as for `serve`: `--model`, `--preset`, `--system`, `--max-new-tokens`, and the rest of `sophon-cli chat --help`. `--approval-timeout` sets how long an approval waits for an answer (300 seconds by default). `--debug` opens the web inspector, for development only.

## Try it on Windows

Run these in PowerShell or Windows Terminal from the repo root:

```powershell
uv sync --extra tui --extra app
uv run sophon-cli app
```

The window and the shortcuts below are not tested on Windows yet; see "What is not tested".

## Try it on Linux

On a Linux desktop (KDE Plasma under Wayland or X11 in this project's setup):

```bash
uv sync --extra tui --extra app
uv run sophon-cli app
```

The Qt backend uses the desktop's own window frame, so the title bar and window controls are the desktop's. Alt+F4 closes the window; Ctrl+Q closes it from inside the page.

## Window behaviour

- **One window per project.** A second `sophon-cli app` for the same folder stops with "Sophon is already open for <folder>. Close its window first." It does not start a second server. The lock is released by the operating system when the process ends, including after a crash. The window does not raise itself to the front yet.
- **Size and position** are remembered in `~/.sophon/native/window.json` on every OS, and used the next time. A damaged file is logged and ignored. The window never opens smaller than 900 by 600.
- **Dark from the first frame.** The window's background is `#0b0d11`, so it does not flash white before the page paints.
- **Copy, paste and select all** use the native shortcuts. Text in the transcript and the terminal view can be selected and copied; the rail, the top bar and the buttons are not selectable, so clicks on chrome do not highlight.
- **No bounce.** The page does not scroll or bounce past its edges.
- **Title bar.** On macOS the page runs up under a clear title bar with the traffic lights; the top 28 points move the window, and a double click there zooms it. On Windows and Linux the native title bar is kept. Dragging the rest of the page does not move the window.
- **Links** to other sites open in the system browser and never inside the window. Anything that is not a web address (for example `file:`) is refused. Links come only from replies, and the page's content rules forbid loading anything from another site.
- **Developer tools** are off. `--debug` turns them on for one run.
- **Logs.** A window started from a terminal writes its log to `~/.sophon/native/logs/app.log`. Errors that happen during startup are printed to the terminal and written there too.

## Change the project

Click the project's name at the bottom of the list of chats. The menu shows the recent projects, and "Choose a folder" opens the system's folder dialog. Sophon then closes its window and starts again in the other folder, so nothing of the first project is left in the process, also not what its `.env` set. The options of the first start are kept; a relative path in one of them now counts from the new folder. The chats of the first project are in its list when you come back. It is not possible while a chat is working, or when the other project is open in another window.

From the terminal: `sophon-cli app --project FOLDER`. As with every command, the `.env` that counts is the one of the folder you run it in. A page of `sophon-cli serve` stays in the project that `serve` was started in.

## Settings

Cmd+, (Ctrl+, on Windows and Linux) opens the settings: keys, which tools the model can use, and which key sends. See [serve](serve.md#settings).

## Dictate

The microphone under the message box writes down what you say, on this computer: [serve](serve.md#dictate). On a Mac, run `sophon-cli app --install` again if the app was installed before this was added.

## Read aloud

**Read aloud** below a reply reads it with a voice of this computer: [serve](serve.md#read-aloud).

## Talk

The button with the sound wave starts a conversation by voice: [serve](serve.md#talk).

## Attached files

Use the **+**, drop files on the window, or paste a picture. What the model gets of each: [serve](serve.md#attached-files).

## Saved chats

The chats of a project are in the list again after a restart. A new window starts a new chat. Where they are kept and what Delete removes: [serve](serve.md#saved-chats).

## Keys

| Key | macOS | Windows and Linux |
| --- | --- | --- |
| Close the window (and stop the server) | Cmd+W, Cmd+Q | Alt+F4, Ctrl+Q |
| Copy, paste, select all | Cmd+C, Cmd+V, Cmd+A | Ctrl+C, Ctrl+V, Ctrl+A |
| Send, newline, stop a turn, answer an approval | Enter, Shift+Enter, Esc, 1 / 2 / 3 | the same |

Cmd+W and Cmd+Q come from the macOS menu that pywebview builds. Ctrl+Q is handled by the page, which asks the server to close the window; the route is tested, and the key press itself was not sent in this session.

## What was tested

Be clear about what has been run and what has not:

- **Run here (Linux, WSLg, no model):** `sophon-cli app` started the server, opened one window on the Qt backend, loaded the page with no token in the address, and closed when the quit route was called. The run returned 0. A screenshot of the window was not captured: WSLg does not allow a screen grab of the root window from this session. What the window looks like has not been checked by eye on this run.
- **Run on macOS with Ollama (gemma4:26b):** the window and its look, a reply, reading a file, an approval allowed and denied with the buttons, a running command in the opened project, Stop during a reply, Cmd+W, the refusal of a second window, and size and position across runs. That a click on the title strip reaches the strip was checked; the drag itself was not done by hand.
- **Not run:** Windows, or a Linux desktop; LM Studio; the 1/2/3 keys and Cmd+Q in the window.
- **Known gaps:** no focus of an existing window for a second `app` (it refuses instead); on Windows without WSL a command's output appears only when it finishes, the same as `serve`.

## Double-click app

`sophon-cli app --install` adds a double-click Sophon for this installation. It starts the same window, from the same environment that ran `--install`, so it uses the installed code and needs no bundled Python. It is not an installer: nothing is signed, and the entry is removed with `--uninstall`. On macOS, a `Sophon.app` that `--install` did not write (or a link with that name) is never replaced or removed; the command says so and stops. A failed `--install` keeps the earlier app.

```bash
uv run sophon-cli app --install      # or --uninstall
```

- **macOS:** `~/Applications/Sophon.app`, with the Sophon icon (a rounded tile with the system's padding, from `sips` and `iconutil`). The launcher starts without a Terminal window. Run `--install` on the Mac where the app is used.
- **Windows:** a Start Menu entry, "Sophon", with the Sophon icon. It starts `pythonw.exe` so no console appears. The Start Menu entry is created with PowerShell and WScript.Shell.
- **Linux:** `~/.local/share/applications/sophon.desktop`, the icon in `~/.local/share/icons/hicolor/1024x1024/apps/sophon.png`, and a launcher script in `~/.sophon/native/bin/sophon-app`. The desktop entry sets `StartupWMClass=Sophon`.

**Which project opens.** A double-clicked Sophon opens the project used last, from the double-click app or from `sophon-cli app` in a terminal. With none remembered, a hidden window asks for a folder with the system's folder dialog and appears after you choose one. The list of recent projects is `~/.sophon/native/recent.json`, most recent first, up to eight. A project that is open in another window is named in the window, and nothing else starts. Started this way, or by a change of project, Python does not import modules from a project folder; an entry that `--install` wrote before this was added is safe too.

**When it fails.** A double-clicked app has no terminal, so a startup failure (for example a port that cannot be bound) shows a page in the window with the message and the log path. The log is `~/.sophon/native/logs/app.log`.

**macOS details.** A bundle made by a command on this Mac is not quarantined, so the "unidentified developer" prompt is not expected for it. That is what macOS does for files it did not download; it was not tested on a Mac for this document. The menu bar says Sophon however the window was started. The Dock shows the Sophon icon in both cases; its name there comes from the bundle, so a window started from a terminal can still be named Python.

**What is not tested:** all three entries have only been written and removed by tests on Linux (contents, idempotent install and uninstall). The Windows shortcut, the taskbar grouping (`dev.sophon.app` is set at runtime), the macOS bundle and its icon, the Linux menu entry and its icon, and the folder dialog have not been run on their own systems.

## Packaging

The double-click entries above use the installed Sophon. A self-contained installer (a `.app` or `.dmg` that carries its own Python, an MSI, an AppImage) is a separate step. The comparison of the options for this repository, and what each needs, is in [app-packaging.md](app-packaging.md).
