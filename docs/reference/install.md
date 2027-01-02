# Install and deploy

Detailed setup: the WSL + Windows two-tree layout, single-tree Linux, and troubleshooting. Quick start is in the [README](../../README.md).

Edit in **WSL**. Run the Textual TUI from **Windows** (Store PowerShell + Windows Terminal). Those are two trees:

| Tree | Path | Role |
| --- | --- | --- |
| WSL checkout | `/home/philipp/software/python/Signal Processing/NLP/Personal/sophon` | git, Cursor, Linux `.venv/bin/sophon-cli` |
| Windows deploy | `C:\Software\Python\NLP\Personal\sophon` (`SOPHON_WINDOWS_ROOT`) | GPU TUI, `.venv\Scripts\sophon-cli.exe` |

Do not run `uv sync` from both sides on the same folder. WSL `uv sync` writes POSIX `.venv`. Windows `uv sync` writes PE `.exe` files.

## WSL (code) then Windows (TUI)

From the WSL checkout:

```bash
uv sync --extra tui --extra finetune
sophon-cli deploy-windows
```

That rsyncs source onto `C:\Software\Python\NLP\Personal\sophon` (keeps Windows `.venv` and `models`), writes the Windows Terminal **sophon** profile (Store `pwsh.exe` + `scripts\start-sophon-chat.ps1 -Foreground`), and runs `uv sync` on Windows if `sophon-chat-tui.exe` is missing. The sync installs the `tui`, `finetune` and `app` extras. To run it again, for example after the required Python version changed, add `--sync-venv`.

Open the **sophon** profile in Windows Terminal, or:

```bash
sophon-cli chat --windows --preset llama2_7b_chat
```

Override the deploy path with `SOPHON_WINDOWS_ROOT`. Profile-only:

```bash
sophon-cli tui-profiles install
sophon-cli deploy-windows --profile-only
```

From **Store PowerShell** on the deploy tree:

```powershell
cd C:\Software\Python\NLP\Personal\sophon
.\scripts\deploy-windows.ps1
.\.venv\Scripts\sophon-cli.exe chat --preset llama2_7b_chat
```

Optional Unsloth backend: add `--extra finetune-unsloth` to `uv sync`.

## Omarchy / Arch (single tree)

On a Linux host with no Windows deploy tree, keep one checkout. Do not set `SOPHON_WINDOWS_ROOT`.

```bash
uv sync --extra tui --extra finetune
cp .env.example .env
sophon-cli chat --no-spawn-window --preset llama2_7b_chat
```

Headless / SSH:

```bash
sophon-cli chat --interface repl --preset llama2_7b_chat
```

The confined shell modes use bubblewrap only from `/usr/bin`, `/bin` or the NixOS system profile, and only if root alone can change it. Install the distro package. A copy from Homebrew, a Nix user profile or `/usr/local` is not used, and commands fail with `error: sandbox unavailable`.

Optional: open the same command in kitty, wezterm, konsole, or gnome-terminal. Native desktop spawn tries them in that order when they are on PATH. If none are present, use `--no-spawn-window`.

LM Studio / Ollama on localhost work the same as on WSL. GPU Hugging Face weights need a CUDA-capable `uv` venv on this machine. Do not `uv sync` a Windows PE venv into this tree.

## WSL-only (no Windows TUI)

```bash
uv sync --extra tui --extra finetune
sophon-cli chat --linux --preset llama2_7b_chat
```

## macOS (Apple Silicon, single tree)

One checkout, like Arch. Do not set `SOPHON_WINDOWS_ROOT`.

```bash
uv sync --extra tui --extra finetune
cp .env.example .env
uv run sophon-system-check              # expect: mps built=True available=True, recommended_device='mps'
uv run sophon-cli chat --no-spawn-window
```

`uv sync` pulls torch from PyPI on macOS. The CUDA index in `pyproject.toml` only applies to Linux and Windows. Headless: `--interface repl`.

**Backends.** Same `auto` order as elsewhere: Ollama (`brew install ollama`), then LM Studio (start its local server on port 1234), then Hugging Face presets. HF weights load onto MPS, and sophon sets `PYTORCH_ENABLE_MPS_FALLBACK=1` for ops MPS lacks. bitsandbytes needs CUDA, so `--qbit 4|8` and `--quantization 4bit|8bit` fail with an error on HF weights. Size models for unified memory at full precision (bf16 takes about 2 bytes per parameter). For a 4-bit 27–31B model, use a quantized build in LM Studio or Ollama, or try the MLX engine below (tested with Gemma 4 12B only).

**MLX engine (faster local HF models).** Convert a downloaded HF model to 4-bit MLX once, and sophon loads it through [MLX](https://github.com/ml-explore/mlx) instead of PyTorch on MPS:

```bash
uv sync --extra tui --extra mlx
uv run sophon-mlx-convert models/google-gemma-4-12b-it   # writes models/google-gemma-4-12b-it-mlx-4bit
```

The conversion reads the local weights; it downloads nothing. For Gemma 4 12B it took 8 s and peaked at 9.8 GB. Selecting the model as before then logs `engine=mlx`. The HF processor still builds prompts and parses tool calls. Follow-up turns reuse the cached prompt up to the latest message, so only the new part is processed. On an M5 Pro, Gemma 4 12B went from 1.2–1.7 tok/s (bf16, MPS) to about 32 tok/s while generating and 1,000 tok/s on the prompt, in 8 GiB.

- Images and LoRA adapters need PyTorch. An adapter loads through PyTorch on its own, and an image is refused with a hint. `SOPHON_HF_ENGINE=torch` forces PyTorch for everything.
- The MLX build is text only. Delete the `-mlx-4bit` folder to go back to PyTorch.
- Load the HF folder (`/model models/google-gemma-4-12b-it`). `/model` on the `-mlx-4bit` folder itself loads that HF folder too, which has to stay next to the conversion: the processor and chat template come from it. With `SOPHON_HF_ENGINE=torch`, on Linux or Windows, or with a LoRA adapter, that means the full PyTorch weights.
- `--quantization` does not apply: the MLX weights are 4-bit already.
- A repetition penalty (`/rep`) covers the whole conversation, as in PyTorch, so those turns skip the prompt cache.
- `sophon-mlx-convert` only takes a local folder with a `config.json`.

**Spawned window.** Without `--no-spawn-window`, sophon opens the TUI in a new Terminal.app window through `osascript`. macOS may ask once for permission to control Terminal. iTerm2 and Ghostty are not wired up yet.

**Shell sandbox.** `/sandbox read-only` and `/sandbox workspace-write` run shell commands under Seatbelt (`/usr/bin/sandbox-exec`, built in): no file contents or folder listings outside the workspace and the tool folders (names, sizes and link targets stay visible), no `.env`, no network, writes only in the workspace and not in `.git`. Nothing to install. Keep tokens in `.env` rather than exporting them in your shell: a confined command can read the start-up environment and arguments of your processes (details in sandbox.md). The default mode is still `full`: with `SOPHON_SHELL_TOOLS=1`, commands run unconfined until you pick a mode. Details: [sandbox.md](../direction/sandbox.md).

**Not available on macOS:**

- VM sandbox (`/sandbox vm`): `scripts/sandbox-vm.sh` expects Linux with x86 QEMU and KVM.
- `deploy-windows`, Windows Terminal profiles, and the autostart scripts.

**Speech.** `--extra tts` and `--extra sst` are untested on macOS. For SST, the terminal app needs microphone access (System Settings → Privacy & Security → Microphone).

## Launch directory

sophon remembers the directory you started it from. The TUI shell and the editor open there. Repo `AGENTS.md` injection (`/rules`) follows the editor workspace when set, otherwise that launch directory. Model presets and downloads always stay in the install root.

- **Start from a repo:** `cd` into it, then run `sophon-cli chat`. The spawned window and `--no-spawn-window` both open in that directory. With `uv`, use `uv run --project <sophon checkout> sophon-cli chat`. `uv --directory` changes into the checkout first, so sophon would see the install root.
- **WSL → Windows TUI:** the directory travels to Windows as a `\\wsl.localhost\…` path (browsing it is slower). If the path cannot be converted, the Windows TUI opens in the deploy root.
- **Install root:** Windows Terminal profiles, autostart, `start-sophon-chat.ps1`, the Linux `.desktop` entry, and `--interface toad` start in the install or deploy root.
- **Workspace boundary:** the harness workspace stays at the install root. Edits that agents propose under the launch directory therefore always ask for approval.
- **Repo keybinds:** a repo's `.sophon/keybinds.yaml` may only rebind editor-local actions (see `docs/direction/editor.md`). The editor never writes into the launch directory.

## Troubleshooting: Windows Terminal 0x8007010b

`error 2147942667 (0x8007010b) ... Could not access starting directory "C:\Software\Python\NLP\Personal\sophon"` means the Windows Terminal **sophon** profile still points at a folder that was deleted. The Textual app is not the failure. Recreate the deploy tree from WSL:

```bash
cd "/home/philipp/software/python/Signal Processing/NLP/Personal/sophon"
uv sync --extra tui --extra finetune
./scripts/deploy-windows.sh --sync-venv
```

Then open the **sophon** profile, or:

```powershell
cd C:\Software\Python\NLP\Personal\sophon
.\scripts\start-sophon-chat.ps1 -Foreground
```

If the folder exists but the profile is stale: `./scripts/deploy-windows.sh --profile-only`.

## Speech (TTS / SST)

### TTS

Default speech backend is **Pipecat Kokoro** (local ONNX). Install extras:

```powershell
# close sophon-cli / TUI first if Windows locks Scripts\*.exe
uv sync --extra tui --extra tts
```

```bash
SOPHON_TTS_BACKEND=pipecat
SOPHON_TTS_SPEAKER=am_adam
SOPHON_TTS_TOOL=1
```

Chat: `/speak TEXT`, `/tts on|off`, `/tts-backend pipecat|hf-qwen-custom-voice|ollama`. Spoken turns are stored per session. Replay with `/play [last|user|assistant|N] [1x|1.5x|2x]` or the TUI clip row. List with `/clips`. Files live in `data/chat_audio/<session_id>/` (or `~/.cache/sophon/chat_audio` on WSL `/mnt/c` checkouts).

Generation knobs: `/params`, `/temp`, `/top-p`, `/max`, `/seed`, `/rep`. `/max` is the per-reply token budget. LM Studio tool-loop rounds default to unlimited (`/tool-rounds N`, `/unlimited`).

### SST (press to talk)

Microphone capture is **start/stop**, not a timed listen.

| Surface | Start | Stop |
| --- | --- | --- |
| **TUI** | **Speak** next to the prompt, or `Ctrl+L` | **Stop** / `Ctrl+L` / empty Enter. Esc cancels |
| **REPL** | `/listen` | Enter or `/listen` again. `/listen cancel` discards |

```powershell
uv sync --extra tui --extra sst
```

```text
SOPHON_SST=1
SOPHON_SST_MAX_S=120
SOPHON_SST_MIC=
```

`SOPHON_SST_MAX_S` is a safety cap only. Empty ASR output is not inserted into the prompt.

