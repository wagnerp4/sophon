<p align="center">
  <img src="data/assets/logo.svg" alt="" width="88">
</p>

<h1 align="center">Sophon</h1>

<p align="center">
  <b>A coding agent that runs on your own computer, with your own models.</b><br>
  It reads your project, proposes changes and runs commands. You decide what it may do.
</p>

<p align="center">
  <a href="#start">Start</a> ·
  <a href="#what-it-does">What it does</a> ·
  <a href="#terminal-bench">Terminal-Bench</a> ·
  <a href="#documentation">Documentation</a>
</p>

<p align="center">
  <img src="data/assets/app-hero.png" alt="The Sophon app: a chat that found a bug, with a table, code, and a command that waits for approval" width="920">
</p>

## Start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), and [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai) with a model that can call tools.

```bash
git clone https://github.com/wagnerp4/sophon.git && cd sophon
uv sync --extra tui --extra app
cp .env.example .env      # set SOPHON_SHELL_TOOLS=1 in it, to browse the project and run commands
uv run sophon-cli app --project ~/path/to/your/project
```

Then pick your model under the message box. `uv run sophon-cli app --install` adds a Sophon you can open with a double-click. `uv run sophon-cli serve` opens the same chat in your browser, for the folder you start it in.

The app is used on macOS. It is written for Windows and Linux too, but has not been tried on a Windows or Linux desktop yet: see [what was tested](docs/reference/app.md#what-was-tested). For other setups, read [install and deploy](docs/reference/install.md).

## What it does

<table>
  <tr>
    <td width="50%"><img src="data/assets/app-live.png" alt="A chat that shows the output of a test run while it runs"></td>
    <td width="50%"><img src="data/assets/app-access.png" alt="The access menu: read only, project only, full access"></td>
  </tr>
  <tr>
    <td valign="top"><b>Shows its work.</b> Replies, thinking and command output appear as they happen. <kbd>Esc</kbd> stops the model.</td>
    <td valign="top"><b>Lets you set limits.</b> Commands start with full access and ask first. Choose Read only or Project only, and a sandbox enforces it.</td>
  </tr>
</table>

- **Local first.** Models run through Ollama, LM Studio, Hugging Face or MLX. Cloud models are used only if you set them up.
- **Asks first.** When a step needs your OK, you see the whole command and its folder, then allow or deny it.
- **Shows every edit first.** You see what would change in a file. Nothing is written until you choose Apply.
- **Keeps your chats.** Close the app and carry on later, with several chats side by side.
- **Switches quickly.** Change the model, the access level or the project from the window.
- **Follows your rules.** It reads a project's `AGENTS.md` once you trust it.
- **Connects.** Obsidian, Zotero, arXiv, GitHub and MCP servers. It can also [fine-tune models](docs/reference/features.md#commands).

## See a whole codebase

<p align="center">
  <img src="data/assets/code-map.svg" alt="Sophon's own source code drawn as a city: every block is a file, and the tallest, brightest one is chat.py" width="920">
</p>

Every block is a file. Its ground is the lines, its height how often it changed, and its color how complex it is. Tall, bright blocks are where bugs tend to hide. This is Sophon's own code; run it on yours:

```bash
uv run sophon-cli map ~/path/to/your/project                  # the files to look at first
uv run sophon-cli map ~/path/to/your/project --svg city.svg   # this picture
uv run sophon-cli map ~/path/to/your/project/src/app.py        # the functions of a file, and how often they are used
```

In the app, the **Map** tab shows this city for your project. Turn it, zoom in, ask about a file, or light up what a pull request changes, see what uses the changed code, and click through to the diff.

[More about the map](docs/reference/code-map.md)

## Terminal-Bench

[Terminal-Bench 2.0](https://github.com/harbor-framework/harbor) gives an agent real tasks in a container and checks the result with tests. These are small samples of up to 10 tasks, not leaderboard scores.

| Model | Agent | Tasks solved | Details |
| --- | --- | --- | --- |
| Gemma 4 26B, on a Mac | Sophon | *postponed, no result yet* | 10 tasks planned |
| Gemma 12B | Sophon | 0 of 5 | [report](docs/results/gemma-12b-first-runs.md) |
| Nemotron 4B | Sophon, 3 attempts each | 0 of 10 | [report](docs/results/nemotron-4b-baseline.md) |
| Nemotron 4B | Sophon | 0 of 10 | [report](docs/results/nemotron-4b-rerun-and-terminus.md) |
| Nemotron 4B | Terminus 2, for comparison | 0 of 10 | [report](docs/results/nemotron-4b-rerun-and-terminus.md) |

All reports are in [results](docs/results/README.md), with logs and settings for some of the runs. To run it yourself, see [Terminal-Bench with Harbor](docs/integrations/terminal-bench/README.md).

## Documentation

| Page | What is in it |
| --- | --- |
| [The app](docs/reference/app.md) | Install, windows, keys, projects |
| [Browser and API](docs/reference/serve.md) | The page, saved chats, security rules |
| [Orca and other ACP clients](docs/integrations/orca/README.md) | Use Sophon as the agent in another chat window |
| [Features and switches](docs/reference/features.md) | Backends, integrations, speech, fine-tuning |
| [Sandbox workflows](docs/reference/sandbox-workflows.md) | From read-only review to a throwaway VM |
| [Code map](docs/reference/code-map.md) | Where a codebase is large, complex and changed often |
| [Runs without a person](docs/reference/headless-run.md) | `sophon-cli run` for scripts and benchmarks |
| [Command line](docs/reference/cli.md) · [Settings](docs/reference/setup.md) | Reference |
| [Vision](docs/VISION.md) | Where this is going |

**In the terminal.** `uv run sophon-cli chat` starts the older terminal interface, with an editor and a dashboard. It still works, but new work goes into the app, and the plan is to drop it later.

---

<sub>Named after the <i>sophon</i> in <i>The Three-Body Problem</i>: a proton unfolded into a computer. [MIT license](LICENSE).</sub>
