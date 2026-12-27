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
- **Dark from the first frame.** The window's background is `#07090d`, so it does not flash white before the page paints.
- **Copy, paste and select all** use the native shortcuts. Text in the transcript and the terminal view can be selected and copied; the rail, the top bar and the buttons are not selectable, so clicks on chrome do not highlight.
- **No bounce.** The page does not scroll or bounce past its edges.
- **Title bar.** The native title bar is kept. Dragging the page to move the window is off: a drag area in the page is not verified on all three systems yet, so the window is moved by its title bar only.
- **Links** to other sites open in the system browser and never inside the window. Anything that is not a web address (for example `file:`) is refused. The page itself has no outside links, and its content rules forbid loading anything from another site.
- **Developer tools** are off. `--debug` turns them on for one run.
- **Logs.** A window started from a terminal writes its log to `~/.sophon/native/logs/app.log`. Errors that happen during startup are printed to the terminal and written there too.

## Keys

| Key | macOS | Windows and Linux |
| --- | --- | --- |
| Close the window (and stop the server) | Cmd+W, Cmd+Q | Alt+F4, Ctrl+Q |
| Copy, paste, select all | Cmd+C, Cmd+V, Cmd+A | Ctrl+C, Ctrl+V, Ctrl+A |
| Send, newline, stop a turn, answer an approval | Enter, Shift+Enter, Esc, 1 / 2 / 3 | the same |

Cmd+W and Cmd+Q come from the macOS menu that pywebview builds; that menu is in pywebview's source, and it was not run on a Mac for this document. Ctrl+Q is handled by the page, which asks the server to close the window; the route is tested, and the key press itself was not sent in this session.

## What is not tested

Be clear about what has been run and what has not:

- **Run here (Linux, WSLg, no model):** `sophon-cli app` started the server, opened one window on the Qt backend, loaded the page with no token in the address, and closed when the quit route was called. The run returned 0. A screenshot of the window was not captured: WSLg does not allow a screen grab of the root window from this session. What the window looks like has not been checked by eye on this run.
- **Not run:** on macOS, Windows, or a Linux desktop; the model paths (LM Studio and Ollama `--model`) for `app`; a live approval; a running command; Stop during a turn; the 1/2/3 keys; the window's size and position memory across runs on each OS.
- **Known gaps:** no focus of an existing window for a second `app` (it refuses instead); no drag by the page; tool output appears when a command finishes, the same as `serve`.

## Packaging

`sophon-cli app` runs from the repo's environment. It is not yet a double-clickable app with an icon. The options for that, and the work each one needs, are in the same section of [direction/chat-app.md](../direction/chat-app.md).
