# Features and switches

What Sophon can do beyond the chat, and how to turn each part on or off. The [readme](../../README.md) has the short version. All environment settings are in [setup.md](setup.md).

## Requirements

- **Python** 3.11+, dependencies per [pyproject.toml](../../pyproject.toml) (Torch, Transformers, accelerate, bitsandbytes, Pillow)
- Hugging Face: public models download without a token. Gated checkpoints (Llama, some Gemma) need an [HF_TOKEN](https://huggingface.co/docs/hub/security-tokens) and the license accepted on the model page. A download that needs a token asks for it in chat and restarts once it is saved (`/key huggingface` sets it any time, or use [hf auth login](https://huggingface.co/docs/huggingface_hub/guides/cli))
- Enough **disk / RAM / GPU** for the checkpoint and quantization you pick

## Commands

```bash
sophon-cli app [--project FOLDER] [--model M]   # the chat in its own window (needs --extra app)
sophon-cli serve [--port N] [--no-open]         # the same chat in a browser on this machine
sophon-cli chat [--windows] [--preset gemma4_12b_it] [--interface repl|toad|inline]
sophon-cli chats list|rename|delete             # the saved chats of this project
sophon-cli map [FOLDER] [--svg FILE]            # where the code is large, complex and busy, see code-map.md
sophon-cli map [FOLDER] --folders               # which folders use which, and what goes against the others
sophon-cli map [FOLDER] --improve               # what is hard to change: functions, files, uses between folders
sophon-cli review [changes|branch|pr N] --steps  # a change block by block, what can break most first
sophon-cli run                                  # one task without a person, see headless-run.md
sophon-cli deploy-windows                       # WSL checkout -> Windows deploy tree + Terminal profile
sophon-cli finetune --preset llama2_7b_chat --dataset gsm8k_instructions
sophon-cli finetune --recipe config/finetune/qa-chain.yaml
```

## Model backends

`SOPHON_CHAT_BACKEND=auto` picks Ollama (`OLLAMA_HOST`), then LM Studio (`SOPHON_LM_STUDIO_HOST`), then Hugging Face presets. `/models` (`Ctrl+M`) lists all sources and switches backend on selection. `/context` sets how much of the chat the model sees, and `/thinking` how hard it thinks: see [serve](serve.md#model-access-and-agentsmd).

## Tool calls written as text

Some local models put a tool call in the reply text instead of the server's `tool_calls` field. On LM Studio and other OpenAI-compatible local routes Sophon reads the common shapes (`<tool_call>` JSON, `<function=…><parameter=…>` XML, and a fenced JSON reply) when the server returned no structured call, and only for a tool that was offered in the request. Arguments that do not fit the tool's schema are not run; the error goes back to the model. A reply that still shows a call marker (`<tool_call>`, `<function=`, a stray closing tag) with no call read from it is not taken as the answer either: the model is asked to send the call again, up to two times per turn. The switch is `SOPHON_TEXT_TOOL_CALLS` (`on` or `off`), or `SOPHON_LMSTUDIO_TEXT_TOOL_CALLS` for one route. It defaults to on for local routes and off for cloud routes. `model.response` in the [event log](event-log.md) records which path made the calls.

## Reasoning mode

`SOPHON_LMSTUDIO_REASONING=on` or `off` sets the chat template's `enable_thinking` for the LM Studio route. Unset (the default) sends the request unchanged. What each server honours, and how to check it, is in [reasoning control](reasoning-control.md).

## Generation settings

`/params`, `/temp`, `/top-p`, `/max`, `/seed`, `/rep`. Tool-loop rounds default to 25 (`/tool-rounds N`, or `/unlimited`).

## Features

| Area | What | Toggle / commands |
| --- | --- | --- |
| MLX | Local HF models through 4-bit MLX on Apple Silicon, over 10x faster than PyTorch on MPS ([install](install.md#macos-apple-silicon-single-tree)) | `uv sync --extra mlx`, `sophon-mlx-convert models/<name>`, `SOPHON_HF_ENGINE=torch` |
| TTS | Pipecat Kokoro (local ONNX), replay per session | `uv sync --extra tts`, `/speak`, `/tts on\|off`, `/play`, `/clips` |
| SST | Press-to-talk mic capture | `uv sync --extra sst`, TUI **Speak** / `Ctrl+L`, REPL `/listen` |
| Obsidian | Read-only vault tools via Local REST API | `SOPHON_OBSIDIAN_TOOLS=1`, `/obsidian-status` |
| Zotero | Library tree, search, read, metrics | on when reachable, `/zotero-status` |
| arXiv | `arxiv_search`, `arxiv_get_paper` for local models | `SOPHON_ARXIV_TOOLS` (default on), `/arxiv-status` |
| Shell | Workspace shell with Landlock/bwrap sandbox | `SOPHON_SHELL_TOOLS=1`, `/sandbox [NAME\|list\|assign\|persist\|enter\|leave]`, profiles in `.sophon/harness.yaml` |
| VM sandbox | `shell_exec` inside a disposable QEMU Ubuntu VM | `/sandbox vm` or a `backend: vm` profile, `/vm status\|up\|down\|reset\|exec` |
| Harness | Plan / chat / agent modes, allow/ask/deny rules | `/mode`, `/permissions`, `.sophon/harness.yaml` |
| Agent rules | `AGENTS.md` compiled from an Obsidian rules vault (repo layer, then across-repo layer); `CLAUDE.md` imports it | `sophon-cli rules sync\|check\|list`, vault path `SOPHON_AGENT_VAULT` (default `~/Linux-PC/Agents`) |
| Your own instructions | A text of yours that goes with every message in every chat (`~/.sophon/instructions.md`), in the terminal and in the app's settings | `/instructions`, `SOPHON_INSTRUCTIONS` |
| Repo rules in chat | The current repo's `AGENTS.md` (and nested ones for the open editor file) is injected into each chat turn, capped by size, only after you trust the repo (`~/.sophon/trusted-rules.txt`; separate per OS user, so WSL ≠ Windows) | `/rules`, `/rules trust`, `/rules show`, `/rules off`, `SOPHON_RULES`, `SOPHON_RULES_CHARS` |

Slash commands work in the terminal chat. The integrations have their own pages: [Obsidian](../integrations/obsidian/README.md), [Zotero](../integrations/zotero/README.md), [search](../integrations/search/README.md), [MCP](../integrations/mcp/README.md), [GitHub](../integrations/github/README.md).
