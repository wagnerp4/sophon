# Packaging the app: options for a self-contained install

This is the write-up for the next step after `sophon-cli app --install`. It compares the options for building a Sophon that a person can install without a Python environment. Nothing here is built yet; the double-click entries in [app.md](app.md) already cover users who have the repo's environment.

## What has to be packaged

- **The Python code** (`sophon`, about the size of the wheel) and its required dependencies, including pywebview.
- **The optional stacks** are the problem. `torch` with CUDA is several gigabytes; MLX and the TTS and STT stacks add more. A self-contained app should not carry them. The extras (`tui`, `finetune`, `tts`, `sst`) stay optional, installed by the user when they want them.
- **The window**: the system web view on each OS (WKWebView, WebView2, Qt WebEngine via `pywebview[qt]`). The Linux Qt backend is large on its own.

## The options

| | Briefcase (BeeWare) | PyInstaller | Tauri shell with a Python sidecar |
| --- | --- | --- | --- |
| What it makes | `.app` and `.dmg` on macOS, MSI on Windows, AppImage / Flatpak on Linux | One-folder or one-file executables; `.app` on macOS | A Rust shell with its own installers (`.app`, `.dmg`, MSI, AppImage); Python runs as a separate sidecar process |
| The window | Briefcase's own native shell (a GUI toolkit or web view); pywebview is not its default | Runs pywebview as usual | The Rust shell's web view; the page talks to the sidecar over local HTTP or stdio |
| Bundled Python | Yes, a standalone CPython per platform | Yes, the interpreter is frozen into the bundle | Yes, the sidecar is a frozen or bundled interpreter |
| Size | Python plus the packages; the optional stacks left out | Similar; one-file builds unpack at every start | Shell small; the sidecar is the same size as in the other two |
| Start time | Quick (a normal Python start) | Noticeably slower for one-file builds; one-folder is fine | Two processes to start; the shell is fast |
| Signing and notarization | Its macOS tooling signs and can notarize; needs a Developer ID | Needs the same signing steps added by hand | Needs the same signing steps; Tauri has helpers for them |
| Updates | Not built in; the bundle is replaced by hand or by a later tool | Not built in | Tauri has an updater plugin |
| Cost to adopt | Medium: a new project layout, the dependencies declared in it | Low to start, but the hidden imports and the optional stacks need care | High: Rust toolchain, a second process, the sidecar protocol, and a second place where the security rules must hold |

## What this repository needs from any of them

- The **security rules** (loopback only, token, Host and Origin checks, a strict CSP) do not change with the packaging. The in-process server in `sophon-cli app` is the same code in all three options.
- **The optional stacks must stay out** of the bundle. Each option can exclude them, but the code imports some of them lazily, so the build must be tested without them and with them installed afterwards.
- **Each installer is built on its own OS.** A `.app` or `.dmg` is built on macOS, an MSI on Windows, and an AppImage on Linux. This worker runs on Linux and cannot build the macOS or Windows artifacts. CI on macOS and Windows runners would do it, but CI is down for billing right now.
- **Distributing** a macOS app to other people needs an Apple Developer ID for signing and notarization. A bundle that only runs on the owner's Mac does not.

## Recommendation

**Briefcase, for macOS first.** It makes a real `.app` and `.dmg` from the Python project, it bundles a standalone Python, and it keeps the optional stacks outside the bundle. The window should stay pywebview, with `sophon-cli app`'s entry point as the app's start. Whether Briefcase's own window can host pywebview is not checked yet, so that is the first thing the spike must answer. PyInstaller is the fallback if the spike shows Briefcase cannot run pywebview's Cocoa backend cleanly. Tauri is not recommended for now: it adds a Rust toolchain and a second process for an app that already has a local server and a web page, and its main benefit (a native updater) is not needed yet.

Order of work, when the owner asks for it:

1. A spike on the Mac: Briefcase builds a `.app` that runs `sophon-cli app`'s window with the optional stacks left out. Measure the size and the start time, and record them here.
2. Sign with a Developer ID and notarize, if the app is to leave the owner's Mac.
3. Windows (MSI) and Linux (AppImage) on their own machines, or on CI runners once CI works again.

Nothing in this document has been measured. The sizes and start times above are what each option is known to do in general, not numbers from this repository.

## A build script

No build script is included yet. The Briefcase project layout (its own configuration section, which would change `pyproject.toml`) is the first decision, and it belongs in a separate, reviewed change.
