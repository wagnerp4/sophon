# Sophon in Orca and other ACP clients

`sophon-cli acp` runs Sophon as an agent for a program with a chat window of its own. The two talk over the [Agent Client Protocol](https://agentclientprotocol.com) (ACP, version 1) on stdin and stdout. The engine is the one of the app and the terminal: the same models, tools, sandbox, rules and approvals. It is not meant for typing.

## Orca

Orca's native chat offers a fixed list of agents, and Sophon is not one of them. But the program behind an agent can be changed. Some of them start as `<command> acp`, which is what Sophon needs. Two of those do not ask for a minimum version: **Kilo Code** and **MiMo Code**. Pick the one you do not use.

1. Find the full path of Sophon's command. In the Sophon folder, run:

   ```bash
   echo "$PWD/.venv/bin/sophon-cli"
   ```

2. In Orca, open Settings, then Agents, then Kilo Code (or MiMo Code), and put that path in **Command**.
3. Start a new chat with that agent.

Orca shows the name and the icon of the agent whose place Sophon takes. To undo it, clear the Command field.

This was worked out from Orca 1.4.323. Sophon was tested with the official ACP client library, not yet inside Orca. Orca may ask the command for a list of models before the chat starts. Sophon does not answer that, so choose the model in the chat.

If you do not want to change an agent, this works in any Orca terminal: `uv run sophon-cli chat --interface inline`.

## What works

- **Replies, thinking and command output** appear while they are written.
- **Approvals.** The client asks you about each command that needs an answer, and about each edit. Nothing runs or is written without a yes. A command that cannot be shown in full can only be denied.
- **Edits** come as a diff. Apply writes the file at once.
- **Model and access level** are in the client's menus. A choice counts for this chat only. New chats start with the model that you chose in the app.
- **Stop** ends the model's reply and denies an open question.
- **Saved chats.** A chat can be opened again. Chats also show in the Sophon app.
- **Files in a message.** Linked files are named by their path. Attached text goes into the message. Images are not supported.

## Limits

- **Orca's own permission setting comes first.** With full access there, Orca answers Sophon's questions with yes, and you do not see them.
- **Long questions.** Orca shows the first 4,000 characters of a question. A longer command then stands in the title of the card, in full but without its line breaks. For a longer edit the card points to the diff in the chat.
- **AGENTS.md** is followed only after you trust the project, and each worktree counts as a new one. Open it in the Sophon app, or run `/rules trust` in `sophon-cli chat`. Sophon says so in the first reply.
- **One project for each process.** A second project needs a second process.
- **One place at a time.** Do not use the same chat in Orca and in the app at once.
- **MCP servers** that the client offers are not used. Sophon uses its [own](../mcp/README.md).
- A command that is already running is not killed by Stop, nor when the client closes.

## Options

```text
sophon-cli acp [--approval-timeout SECONDS] [CHAT OPTIONS]
```

An approval that nobody answers is denied after 300 seconds, or after `--approval-timeout`. Other options, such as `--model`, are those of `sophon-cli chat`. Messages for the log go to stderr.

## Methods

| From the client | What it does |
| --- | --- |
| `initialize` | Version 1; can load chats, takes text attachments |
| `session/new`, `session/load` | Start a chat, or open one and send its messages again. `cwd` picks the project |
| `session/prompt`, `session/cancel` | Run a turn, or stop it |
| `session/set_config_option` | `model` or `access`, with a value from the list that was offered |

Other methods get the error `-32601`. Code: `src/cli/acp/`. Tests: `tests/test_acp_server.py`, `tests/test_acp_messages.py`.
