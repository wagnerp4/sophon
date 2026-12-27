<p align="center">
  <img src="data/assets/sophon.jpeg" alt="sophon" width="420">
</p>

<h1 align="center">sophon</h1>

<p align="center">
  Local LLM chat in a native app, the browser or the terminal, and fine-tuning.<br>
  Named after a <b>sophon</b> from <i>The Three-Body Problem</i> -
  a proton unfolded into a higher-dimensional computer.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11+-C9A227?style=for-the-badge&logo=python&logoColor=white&labelColor=0D0D0D" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/model-Gemma%204%2031B-0D0D0D?style=for-the-badge&logo=huggingface&logoColor=C9A227&labelColor=C9A227" alt="Gemma 4 31B">
  <img src="https://img.shields.io/badge/tooling-uv-C9A227?style=for-the-badge&labelColor=0D0D0D" alt="uv">
  <img src="https://img.shields.io/badge/stack-Transformers-0D0D0D?style=for-the-badge&logo=huggingface&logoColor=C9A227&labelColor=C9A227" alt="Transformers">
</p>

<table>
  <tr>
    <td width="50%"><img src="data/assets/app-chat.png" alt="Sophon app: a chat with tool calls, a table, code and a command waiting for approval"></td>
    <td width="50%"><img src="data/assets/nexus-editor.png" alt="Nexus editor view"></td>
  </tr>
  <tr>
    <td align="center"><sub>App: chat, tool calls, approvals</sub></td>
    <td align="center"><sub>Terminal: project tree, editor, preview, chat dock</sub></td>
  </tr>
</table>

Long-term direction (harness, editor, dashboard, swarms, self-evolution): [docs/VISION.md](docs/VISION.md).

## Requirements

- **Python** 3.11+, dependencies per [pyproject.toml](pyproject.toml) (Torch, Transformers, accelerate, bitsandbytes, Pillow)
- Hugging Face: public models download without a token. Gated checkpoints (Llama, some Gemma) need an [HF_TOKEN](https://huggingface.co/docs/hub/security-tokens) and the license accepted on the model page. A download that needs a token asks for it in chat and restarts once it is saved (`/key huggingface` sets it any time, or use [hf auth login](https://huggingface.co/docs/huggingface_hub/guides/cli))
- Enough **disk / RAM / GPU** for the checkpoint and quantization you pick

## Quick start

```bash
uv sync --extra tui --extra finetune
cp .env.example .env
sophon-cli chat                     # single tree (Linux / Arch)
sophon-cli deploy-windows           # WSL checkout -> Windows deploy tree + Terminal profile
```

Editing in WSL and running the TUI on Windows uses two trees. See [docs/reference/install.md](docs/reference/install.md) for the layout, Omarchy/Arch, WSL-only, troubleshooting, and TTS/SST details.

## Run

```bash
sophon-cli chat [--windows] [--preset gemma4_12b_it] [--interface repl|toad|inline]
sophon-cli app [--model M]               # the same chat in its own window (needs --extra app)
sophon-cli serve [--port N] [--no-open]   # the same chat in a browser on this machine
sophon-cli chats list|rename|delete      # the chats that app and serve saved
sophon-cli finetune --preset llama2_7b_chat --dataset gsm8k_instructions
sophon-cli finetune --recipe config/finetune/qa-chain.yaml
```

**App and browser.** `sophon-cli app` opens the chat in a native window (needs `uv sync --extra app`), `sophon-cli serve` in a browser on 127.0.0.1. Both use the same engine and approvals as the terminal and work in the project you start them in. Details: [app](docs/reference/app.md), [serve and its API](docs/reference/serve.md).

**Backends.** `SOPHON_CHAT_BACKEND=auto` picks Ollama (`OLLAMA_HOST`), then LM Studio (`SOPHON_LM_STUDIO_HOST`), then Hugging Face presets. `/models` (`Ctrl+M`) lists all sources and switches backend on selection.

**Tool calls written as text.** Some local models put a tool call in the reply text instead of the server's `tool_calls` field. On LM Studio and other OpenAI-compatible local routes Sophon reads the common shapes (`<tool_call>` JSON, `<function=…><parameter=…>` XML, and a fenced JSON reply) when the server returned no structured call, and only for a tool that was offered in the request. Arguments that do not fit the tool's schema are not run; the error goes back to the model. A reply that still shows a call marker (`<tool_call>`, `<function=`, a stray closing tag) with no call read from it is not taken as the answer either: the model is asked to send the call again, up to two times per turn. The switch is `SOPHON_TEXT_TOOL_CALLS` (`on` or `off`), or `SOPHON_LMSTUDIO_TEXT_TOOL_CALLS` for one route. It defaults to on for local routes and off for cloud routes. `model.response` in the [event log](docs/reference/event-log.md) records which path made the calls.

**Reasoning mode.** `SOPHON_LMSTUDIO_REASONING=on` or `off` sets the chat template's `enable_thinking` for the LM Studio route. Unset (the default) sends the request unchanged. What each server honours, and how to check it, is in [reasoning control](docs/reference/reasoning-control.md).

**Generation.** `/params`, `/temp`, `/top-p`, `/max`, `/seed`, `/rep`. Tool-loop rounds default to unlimited (`/tool-rounds N`).

## Features

| Area | What | Toggle / commands |
| --- | --- | --- |
| MLX | Local HF models through 4-bit MLX on Apple Silicon, over 10x faster than PyTorch on MPS ([install](docs/reference/install.md#macos-apple-silicon-single-tree)) | `uv sync --extra mlx`, `sophon-mlx-convert models/<name>`, `SOPHON_HF_ENGINE=torch` |
| TTS | Pipecat Kokoro (local ONNX), replay per session | `uv sync --extra tts`, `/speak`, `/tts on\|off`, `/play`, `/clips` |
| SST | Press-to-talk mic capture | `uv sync --extra sst`, TUI **Speak** / `Ctrl+L`, REPL `/listen` |
| Obsidian | Read-only vault tools via Local REST API | `SOPHON_OBSIDIAN_TOOLS=1`, `/obsidian-status` |
| Zotero | Library tree, search, read, metrics | on when reachable, `/zotero-status` |
| arXiv | `arxiv_search`, `arxiv_get_paper` for local models | `SOPHON_ARXIV_TOOLS` (default on), `/arxiv-status` |
| Shell | Workspace shell with Landlock/bwrap sandbox | `SOPHON_SHELL_TOOLS=1`, `/sandbox [NAME\|list\|assign\|persist\|enter\|leave]`, profiles in `.sophon/harness.yaml` |
| VM sandbox | `shell_exec` inside a disposable QEMU Ubuntu VM | `/sandbox vm` or a `backend: vm` profile, `/vm status\|up\|down\|reset\|exec` |
| Harness | Plan / chat / agent modes, allow/ask/deny rules | `/mode`, `/permissions`, `.sophon/harness.yaml` |
| Agent rules | `AGENTS.md` compiled from an Obsidian rules vault (repo layer, then across-repo layer); `CLAUDE.md` imports it | `sophon-cli rules sync\|check\|list`, vault path `SOPHON_AGENT_VAULT` (default `~/Linux-PC/Agents`) |
| Repo rules in chat | The current repo's `AGENTS.md` (and nested ones for the open editor file) is injected into each chat turn, capped by size, only after you trust the repo (`~/.sophon/trusted-rules.txt`; separate per OS user, so WSL ≠ Windows) | `/rules`, `/rules trust`, `/rules show`, `/rules off`, `SOPHON_RULES`, `SOPHON_RULES_CHARS` |

Environment reference: [docs/reference/setup.md](docs/reference/setup.md). Integrations: [obsidian](docs/integrations/obsidian/README.md), [zotero](docs/integrations/zotero/README.md), [search](docs/integrations/search/README.md), [mcp](docs/integrations/mcp/README.md), [github](docs/integrations/github/README.md).
