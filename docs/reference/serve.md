# sophon serve

`sophon-cli serve` runs the chat app in a browser on this machine. It is a second front end on the chat engine the terminal uses: the same sessions, the same tools, the same sandbox, and the same approvals. The terminal stays complete on its own; `serve` does not replace any of it. Design and phases: [direction/chat-app.md](../direction/chat-app.md).

It is for one person on one machine. It listens on `127.0.0.1` only and has no accounts, no remote access, and no multi-user mode.

## Try it on macOS

These are the commands to run from the repo root. Python 3.11 and `uv` are needed; see [install.md](install.md).

```bash
uv sync --extra tui
uv run sophon-cli serve
```

The command prints a link such as `http://127.0.0.1:52811/#token=...` and opens it in your browser. Keep the terminal open; Ctrl-C stops the server. Use `--no-open` to print the link without opening a browser, and `--port 8765` to fix the port.

To use a local model on the Mac, name the backend and the model. Sessions start on that model, the same as `sophon-cli chat`:

```bash
# LM Studio: start its local server first (default http://127.0.0.1:1234/v1)
SOPHON_CHAT_BACKEND=lmstudio uv run sophon-cli serve --model <model-id-from-LM-Studio>

# Ollama: start the Ollama app or `ollama serve` first (default http://127.0.0.1:11434)
SOPHON_CHAT_BACKEND=ollama uv run sophon-cli serve --model <model-name>
```

Set `OLLAMA_HOST` or `SOPHON_LM_STUDIO_HOST` if the server is elsewhere on the machine. Options that `serve` does not know (`--model`, `--preset`, `--system`, `--max-new-tokens`, and the rest of `sophon-cli chat --help`) are chat options and apply to every session the server starts.

## Start options

| Option | Effect |
| --- | --- |
| `--port N` | Port on `127.0.0.1`. The default `0` picks a free port and prints it. |
| `--no-open` | Print the link and do not open a browser. |
| `--approval-timeout S` | Seconds an approval waits for an answer before it is denied. Default `300`. The server always has a timeout. |
| chat options | Passed to the chat parser, as in `sophon-cli chat`. |

## Security rules

These hold for every request and are tested in `tests/test_serve_*.py`.

- **Loopback only.** The socket binds `127.0.0.1`. Every request needs a `Host` of `127.0.0.1:<port>` or `localhost:<port>`, which stops DNS rebinding.
- **Token.** A new 32-byte token is made at each start. The link carries it in the URL fragment, which a browser does not send to the server. The page sends it in the `X-Sophon-Token` header on every API request. Anyone who can read the terminal can read the link, so treat it like a password.
- **Posts.** A state-changing request needs this server's `Origin` and a `Content-Type` of `application/json`. A form or a fetch from another site cannot pass. There are no CORS headers.
- **Bodies.** A body is capped at 64 KiB, an attached file at 25 MB, a recording at 10 MB, and needs a `Content-Length`. Bad JSON is a 400, never a crash.
- **Static files.** Only the files named in `cli/serve/static.py` are served. Nothing is read from a path the request names. The page itself needs no token, because it holds no data; every session, event and setting is behind the token.
- **Content policy.** Every reply sends `Content-Security-Policy: default-src 'self'; script-src 'self'; ...` with no inline script and nothing from another origin. Model and tool text is shown as text, never as HTML.
- **The engine decides.** The client never sends rule text, the definition of a sandbox, or a permission mode. It can choose a model, its context size and thinking level, a sandbox, trust in `AGENTS.md` and which tools are on, by a name from the list that the engine offers; anything else is refused and changes nothing. Approvals are answered by id; an unknown, expired or already-answered id changes nothing and is refused. A `persist` answer is accepted only when the engine offers it for that request, and a request too long to show in full can only be denied.
- **Timeouts.** An approval that nobody answers in time is denied. The model is told that nobody answered, not that you refused, and nothing more is asked in that turn: whatever else needs your permission is not run. Your next message starts afresh. A stalled client cannot hold a connection past 30 seconds.

## The workspace page

The session works in the project `serve` or `app` was started in: the git repository that holds the current folder, or the folder itself. Its `AGENTS.md`, skills and hooks load only after `/rules trust`. Its `.sophon/harness.yaml` can always restrict (mode, sandbox, ask and deny rules), but its allow rules, a wider `workspace`, and the no-prompt VM sandbox count only for a trusted repository. What you forbid in the Sophon folder's own policy (deny and ask rules, mode, sandbox) also holds in every project you open; its allow rules do not carry over. Memory, local model folders, the spending caps and the spend ledger stay with the Sophon installation.

The page has a sidebar and the chat. The sidebar lists the chats, each named after its first message (a blue dot means it is working, an amber dot that it needs an answer), and shows the project and branch. The header has the Chat / Terminal switch and a button for the details panel. The model and the access level (full, or the sandbox profile) stand under the message box.

- **Transcript.** Replies show as markdown: headings, lists, tables, quotes, code blocks with a Copy button, and links, which open in the system browser and show their address on hover. A tool call is one line with its state and time; a click opens its output (the last 200 lines). A refused call holds the sandbox's line, which says the call will not be run again.
- **Approvals.** A card asks for each call that needs a person's answer. It shows the whole command, the folder it runs in and the sandbox (a command over 16 000 characters cannot be shown in full and can only be denied); characters that could disguise a command are written out (`\u202e`). Allow once, Always allow (this exact command; only for the in-project, undoable risk, and only when the engine offers it), and Deny. A call that leaves the sandbox or cannot be undone has no "always" choice.
- **Edits.** When the model proposes a change to a file, a card shows the diff with Apply and Discard. Apply writes the file at once and tells the model so; there is no review queue here and no "always". The file is left alone when it changed after the model's edit was made, when its path leads somewhere else by then, or when it is not UTF-8 or mixes line endings. You are not asked at all when you could not check the change: the diff is over 16 000 characters, the new text has a carriage return or half a character in it, or a changed line or the file name has text that looks like a secret, which is masked on screen. There is no undo button: use git. The access level limits commands, not edits: Apply also writes with Read only.
- **Run end.** A run that did not complete says how it ended, with the same words as `sophon-cli run`: Finished, not verified, Cut off, Out of time, Out of rounds, Stopped by you, and so on. Some endings offer Continue, which sends a short message asking Sophon to pick up.
- **Details.** Context by section (from the last finished turn), the files a write changed, the completion check when one ran, and this session's settings.
- **Terminal view.** The same records as monospace lines. Approvals are answered in the Chat view. It does not change the session; switching back shows the same transcript.

Keys: Enter sends, Shift+Enter is a newline, Esc stops a running turn, and 1, 2 or 3 answer an approval card that has the keyboard focus. A new card takes the focus unless you are typing, and keys typed in the first moment go to the message box. A command longer than the view opens at its start, and 1 and 2 work only once its end is in view. Cmd+N (macOS) or Ctrl+N starts a new chat; in a browser, the browser may keep that key for itself.

Limits of this version, stated plainly:

- Stop closes a running model request at once, so the server stops generating, and denies an approval that is waiting. The local Hugging Face and MLX backends have no request to close: there, Stop takes effect before the next step. A command that is already running is not killed.
- The page does not run the completion check. It runs only in `sophon-cli run --completion-checks`.
- A reply appears while it is written with Ollama, LM Studio, OpenAI and Gemini. Anthropic models and the local Hugging Face and MLX backends still show it when it is complete. The terminal views do not show it in progress yet.
- The model's thinking shows while it thinks, with the same servers and when they send it. It is not recorded, so it is gone once the reply starts.
- A command's output shows while it runs, except on Windows without WSL. Many programs keep their output back when they do not write to a terminal, as in the sandbox: then it still comes late.
- After Stop, the text shown so far stays in the transcript, but the model does not see it in the next turn.
- Fonts are the system's own (San Francisco, Segoe UI, or what the desktop sets). Nothing is loaded from a CDN.

## API

All paths are under `/api`. Replies are JSON unless noted. Every API request needs `X-Sophon-Token`.

| Method and path | Body | Reply |
| --- | --- | --- |
| `GET /api/dictation` | | `{"state", "done", "size", "error"}`: if the speech model is `ready`, `missing` or `loading`, and how many bytes of it are here |
| `POST /api/dictation` | `{"do": "download"}` or `{"do": "prepare"}` | The same. Fetches the model, or loads it into memory |
| `POST /api/dictation/audio` | Sound as `application/octet-stream`: 16 bits, one channel, 16 000 samples in a second, 5 minutes at most | `{"text": "..."}`, empty when nobody spoke. `409` when the model is not here |
| `GET /api/sessions` | | `{"sessions": [{id, title, running, asking, question, turns, updated_at, open}]}`, the last used first. `asking`: an approval waits for an answer; `question` is its id, else empty. `open`: false for a saved chat that is closed; any other request for it opens it, or answers `409` when 8 chats are open and all of them work. |
| `GET /api/search?q=...` | | `{"chats": [{id, title, count, message}], "cut"}`: the chats that have all the words, at most 30. `message` is the newest one that has them, `{seq, who, text}`, or `null` when only the title does; `count` says how many do. `cut`: there may be more. |
| `POST /api/sessions` | `{"title": "..."}` (optional, 80 characters at most) | `201 {id, title}`. `409` at the session limit (8), when none of the open ones can close: see [Saved chats](#saved-chats). |
| `POST /api/sessions/{id}/rename` | `{"title": "..."}` | `200 {ok, title}` with the title as it was cleaned. |
| `POST /api/sessions/{id}/delete` | `{}` | `200 {ok}`. `409` while a turn runs, `500` when something could not be removed; the chat then stays. |
| `GET /api/sessions/{id}` | | `{id, title}` |
| `POST /api/sessions/{id}/messages` | `{"text": "...", "files": ["att_..."]}`, 16 000 characters and 10 files at most; `files` can be left out | `202 {"turn": n}`. `409` while a turn runs. `410` for a file that does not wait any more. `400` for an empty text without files, or when it starts with a `/word` that names no skill. |
| `POST /api/sessions/{id}/again` | `{"to": N}`, and `"text": "..."` for a new text | `202 {"turn": n}`. Sends the last message once more. `N` is the `seq` of its `message.user` record. `409` while a turn runs, `400` with the reason when it cannot be sent again. |
| `GET /api/sessions/{id}/skills` | | `{"skills": [{name, about}]}`: the skills that `/name` can start |
| `GET /api/sessions/{id}/names?part=...` | | `{"names": [...]}`: up to 8 files of the project for an @name |
| `GET /api/sessions/{id}/file?path=...&part=N` or `&line=N` | | A file of the project to look at: `{path, part, kind, text, next}`. `kind` is `text` (with `line`, the number of its first line, and `lines`, of the whole file), `document` or `image` (with `picture`, a JPEG in base64, and no `text`). `next` is the part that follows, or `null`. `line` asks for the part of a text that has this line. `400` with the reason when it cannot be shown. |
| `POST /api/sessions/{id}/files?name=...` | The bytes of one file, as `application/octet-stream` | `201 {"id", "name", "size", "kind", "readable"}`. The file waits for a message that names its id |
| `POST /api/sessions/{id}/files/{file}/remove` | `{}` | `200`. Drops a file that waits |
| `GET /api/sessions/{id}/events?after=N` | | Server-Sent Events, described below. `Last-Event-ID` is used when present. |
| `GET /api/sessions/{id}/snapshot` | | `{session, facts, latest, last_seq}`: see below. |
| `GET /api/sessions/{id}/options` | | `{models, context, reasoning, access, rules, ...}`: what can be chosen, what is chosen now, and the text of `AGENTS.md`. A model with `asks: true` runs in the cloud. |
| `POST /api/sessions/{id}/model` | `{"name": "ollama:..."}`, and `"cloud": true` for a model with `asks` | `200 {facts}`. `400` for a name that `options` does not offer, `409` while a turn runs. |
| `POST /api/sessions/{id}/context` | `{"name": "16384"}` or `default` | The same. |
| `POST /api/sessions/{id}/reasoning` | `{"name": "high"}` or `default` | The same. |
| `POST /api/sessions/{id}/access` | `{"name": "read-only"}` | The same. |
| `POST /api/sessions/{id}/rules` | `{"root": "...", "trusted": bool}` | The same. `root` must be the project that `options` named. |
| `GET /api/sessions/{id}/review?source=S` | | `{source, title, note, cut, files}`: what changed. `S` is `changes`, `branch` or `pr:NUMBER`. Only `pr:NUMBER` asks GitHub. `400` with the reason when it cannot be read. |
| `GET /api/sessions/{id}/pulls` | | `{"pulls": [{number, title, author, branch, base, draft, body}]}`, the open ones on GitHub, at most 50. `body` is always empty here. |
| `GET /api/sessions/{id}/map` | | `{name, folder, since, cut, files}`: the project's code files. `folder` is where the project lies in its checkout, empty at the top; the paths of `files` start there. A file is `[path, lines, commits, complexity, estimated]`. `400` with the reason when it cannot be read. |
| `GET /api/sessions/{id}/inside?path=P&source=S` | | One Python file from the inside: `{path, lines, parts, links, removed, cut, fits, unplaced}`. `P` starts at the top of the checkout. `S` is as for `review` and shows the file as it is after that change; empty shows it as it is. `parts` holds up to 1,000 `{name, kind, line, lines, complexity, users, tests, tested, change, used_by}`: each function, and what a class (`kind` is `class`) or the file (`rest`, with an empty name) has outside its functions. `users` and `tests` count who uses it outside and inside tests, `used_by` lists the first 20 as `[file, who, sure]`. `tested` is `null` when not all code could be followed, or when it cannot be told for code outside functions. `change` is `new`, `changed` or empty. `links` holds `[from, to, sure]` as places in `parts`, `removed` the functions that the change removes. `fits` is `false` when the code on disk differs too much from the change, and `unplaced` lists other changed files for which that is so, or that cannot be parsed: uses in them can be missing. `400` with the reason when the file cannot be shown. |
| `GET /api/sessions/{id}/impact?source=S` | | `{touched, uses, far, untested, unplaced, cut}`: what uses the Python functions, classes and constants that a change touches. `S` is as for `review`; the change shown last is not read again. `uses` lists `{path, test, total, calls}`; `calls` holds the first 20 of `total`, what is removed first, each as `[who, what, its file, sure, removed]`. `far` lists the files that use those in turn (at most 500), `untested` the changed `[path, name]` that no test leads to (empty when `cut` is true), `unplaced` the files that were not followed fully: the code on disk differs too much from the change, is too long or cannot be parsed. `cut` is true when there is more than was read or listed. `400` with the reason when it cannot be read. |
| `GET /api/sessions/{id}/steps?source=S` | | `{source, title, steps, unplaced, cut}`: a change cut into blocks, in the order to look at them. `S` is as for `impact`. `steps` holds up to 2,000 `{path, name, kind, change, line, added, removed, complexity, users, tests, tested, note, used_by, hunks}`. `kind` is `function`, `class`, `rest` (outside functions) or `file` (all of it), `change` is `new`, `changed` or `removed`. `users`, `tests` and `tested` are as for `inside`, but for code outside functions only the users of what changed count, and `tested` can be `true` where not all code could be followed; `used_by` lists the first 20 as `[file, who, what it uses, sure, removed]`. `hunks` holds the lines of the block as in `review`. `400` with the reason when it cannot be read. |
| `POST /api/sessions/{id}/review` | `{"source": "changes", "focus": "..."}` (`focus` is optional) | `202 {"turn": n}`: the model reviews the change. `409` while a turn runs. |
| `POST /api/sessions/{id}/interrupt` | `{}` | `200 {"running": bool}`. Ends a running model request, denies waiting approvals, and stops the turn before its next step; the run then ends as `cancelled`. |
| `GET /api/settings` | | `{send, tools, keys, key_file, settings_file, version, said}`: the settings of the app. A tool is `{id, name, about, on, needs}`, a key `{id, name, page, saved, removable, outside}`. No key is in it. |
| `POST /api/settings` | `{"kind": "tool", "name": "shell", "value": bool}`, `{"kind": "send", "value": "enter" \| "command"}`, or `{"kind": "key", "name": "openai", "value": "..."}` with `null` to remove it | The same as `GET`, with what to tell the user in `said`. `400` with the reason when nothing was changed. |
| `POST /api/approval/{request_id}` | `{"decision": "once" \| "persist" \| "deny"}` | `200 {"ok": true}`. `404` for an unknown, expired or already-answered id, a `persist` that is not offered, or a `once` or `persist` for a request that was cut (`summary_cut`); nothing changes. |
| `GET /` and the static files | | The workspace page. No token needed; no data. |

Errors are `{"error": "..."}` with the status code. `401` is a missing or wrong token, `403` a foreign Host or Origin, `413` a body or message over the cap, `415` a post without JSON.

### Event stream

`GET /api/sessions/{id}/events` sends one Server-Sent Event per record of the session's event log (see [event-log.md](event-log.md)). The event name is the record's `type`, the `id` is its `seq`, and the `data` is the whole record as JSON. Events arrive in `seq` order.

- **Resume.** Send `Last-Event-ID` (set by the browser on reconnect) or `?after=N`. The stream starts after that sequence number.
- **Gap.** The server keeps the most recent 4 000 records of each session. If a reader asks for records that were dropped, the stream first sends `event: gap` with `oldest_held`. The reader should fetch the snapshot and carry on from there.
- **Reply in progress.** `event: model.partial` holds all of the reply's text so far (`data.text`) and the `span_id` of its `model.request`. It has no `id` and no `seq`: it is not a record, only the newest one is kept, and the `model.response` with that `span_id` replaces it. The last word, a tool call written as text and secrets are held back or masked. Before the reply starts, `data.text` is empty and `data.thinking` holds the end of the model's thinking.
- **Command in progress.** `event: tool.partial` holds the end of what a running command has written (`data.text`) and the `span_id` of its `tool.start`. The same rules apply; the `tool.call` with that `span_id` replaces it.
- **Idle.** A comment line `: ping` is sent every 15 seconds so the connection stays open.

The stream stays open until the client closes it or the server stops. Each message the browser sends is recorded first as a `message.user` event, so the stream alone can rebuild the transcript.

### Snapshot

`GET /api/sessions/{id}/snapshot` returns the facts a view shows without replaying events:

- `session`: id, title, creation time, turns, and whether a turn is running.
- `facts`: `backend`, `model`, `sandbox_mode`, `sandbox_profile`, `network` (`true` or `false`, or `null` when no profile is resolved), `root_create` (`{allowed, explicit}`), `energy` (`{regime}`), `hooks` (the project hook status lines, escaped as the hooks command shows them), `project_root`, `branch` (the checked-out git branch, or `null`), and `context` (`window` is the model's context size in tokens; `window_known` is `false` when that is a guess).
- `latest`: the latest `context.sections`, `turn.usage` and `run.end` records, or `null` when none has been seen yet.
- `last_seq`: the newest sequence number, to resume the stream from.

The snapshot does not carry the sandbox rule text, the harness file contents, or any secret. Environment variables are not included; only the chat settings named above are.

## Approvals in the browser

When the engine would run a call that needs a person's answer, it emits `approval.request` with a `request_id`, the tool, a summary, the reason, the risk (`in-project-undoable` or `leaves-sandbox-or-irreversible`), and the persist rules when they are offered. A proposed edit asks as the tool `apply_edit`, with the diff as its summary. The browser answers with `POST /api/approval/{request_id}`. The `persist` choice is offered only where the engine offers it. Nothing is answered for the browser: if nobody answers within `--approval-timeout`, the engine records `approval.decision` with `decision: timeout` and the call is denied.

## Write while Sophon works

Enter also sends while a reply is written: the message waits above the message box and goes when the reply is done. More text that you send meanwhile joins it.

- **Send now** stops the reply and sends the message at once.
- **Edit** puts it back into the message box, with its files.
- **Stop** or Esc keeps the message from going: it then stays until you press **Send** or **Edit**, or send more text while another reply is written: the two then go together.

Each chat has its own, and it also goes while you look at another chat. It waits in the page, so it is gone when you close or reload the window before the reply is done.

## Copy, edit and try again

The links appear below a message when the pointer or the keyboard is there.

- **Copy** takes the text of any of your messages. Below a reply it takes the reply.
- **Edit** puts your last message back into the message box. Send it, and the new text takes the place of the old one and its answer. Its files go along. A chat that is named after this message gets the new name. A message too long to be kept whole has no Edit. Esc or **Cancel** brings back what you were writing before.
- **Try again** sends your last message as it was, for another answer.

Both work for the last message only, and not while Sophon works. The model forgets the old message and its answer, also in the memory of past chats. **What it did stays done:** files that it changed, commands that it ran and notes that it wrote are not undone. After Sophon was closed, a message with pictures cannot be sent again, one with other files cannot be edited, and one that got no answer can only be edited. A review that Sophon wrote for you can be tried again but not edited. A key in the message shows as `[redacted]` when you edit it, so type it again if the model needs it.

## Commands and skills

Type `/` at the start of a message for a list; arrow keys choose, Enter or Tab takes one.

- **Commands** open what the page has: `/new`, `/model`, `/thinking`, `/context`, `/access`, `/rules`, `/review`, `/map`, `/instructions` and `/settings`. They are done at once, and nothing goes to the model. What you wrote after one stays in the message box.
- **Skills** stand below them, by the name in their `SKILL.md`. `/name` and what you write after it is one message: the model is told to follow the skill for it. The chat shows what you typed. A skill with the name of a command, such as `review`, cannot be started here. While a reply is written, a message with a skill waits alone: nothing joins it. Skills of the project are there only when you trust its `AGENTS.md`.

A word that is neither is refused, and your text stays; `/tmp` alone counts as such a word. A longer path such as `/Users/me/a.pdf` is an ordinary message.

## Attached files

The **+** under the message box, dropping files on the chat, or pasting a picture adds files to the next message: 10 at most, 25 MB each, and 200 MB for all that wait in one chat. A message can also be files alone. Each chat keeps its own until you send them, and a chip shows what each one is.

- **Text** in UTF-8. The model gets it with the message, as with a file named with `@`: 24 000 characters for all files together. It reads the rest of a longer file with its reading tool.
- **Documents.** PDF, Word, Excel, PowerPoint, e-books (`.epub`), Jupyter notebooks and long web pages: the model is told where the file is and opens it with its reading tool, part by part. A model that can see also gets the scanned pages of a PDF as pictures. "Read and edit files" must be on in the [settings](#settings). [What it reads of them](setup.md).
- **Images.** png, jpg, gif and webp go to a model that can see. The last ones you sent stay with it, for questions that follow. The page makes a picture over 2 MB smaller, and turns other formats into JPEG when the browser can open them. When the model cannot see, the chip says so and the model only learns that an image was there. [Who gets images](../integrations/vision/README.md#who-gets-images).
- **Other files,** such as audio or archives: the model gets only the place of the file. The chip says so.

Files wait in a temporary folder that only you can read, and it is removed when the chat or the app closes. A turn that ends without an answer takes its message with it: its images go with your next one, and the chat names the other files to attach again. When you send them they move to the `files` folder of the [saved chat](#saved-chats), and Delete removes them with it. After a chat is opened again, the model still has the text but not the images: attach an image again to ask more about it.

## Dictate

The microphone under the message box records until you click it again, 5 minutes at most. The words then stand where the caret is, for you to check and send. Esc throws the recording away while it runs. If it could not be written down, the button says **Try again** and sends the same recording once more. It finds out by itself which language you speak.

- **The model** is [Whisper large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo). Sophon asks before it downloads it from Hugging Face, once, 1.6 GB. It takes about 3 GB of memory and leaves it 10 minutes after the last recording.
- **Privacy.** It runs on this computer. A recording is only held in memory, never saved and never sent on.
- **Limits.** Speak one language in a recording: after a change of language, words are translated or left out. When nobody speaks but it is not quiet, the model can make up a word. `SOPHON_SST_VAD_RMS` (default `0.012`) sets how loud a sound must be to count.
- **On a Mac,** the system asks once if Sophon may use the microphone. An app that was installed before this version needs `sophon-cli app --install` again.

The terminal has its own [press to talk](install.md#sst-press-to-talk).

## Read aloud

**Read aloud** below a finished reply reads it with a voice of this computer. Click again, press Esc, start to dictate, or open another chat to stop.

- **Code is left out,** and so are the signs of the formatting. A long link is only named by its site.
- **German and English** are told apart by their words. Any other text is read in the language that the browser is set to.
- **Privacy.** Voices that work over the internet, such as Chrome's Google voices, are never used.
- **Better voices** on a Mac: System Settings, Accessibility, Spoken Content (or Read & Speak), System voice. Sophon takes a premium or enhanced voice by itself once it is there.

## Talk

The button with the sound wave starts a conversation. Sophon listens, sends what you said once you pause for about a second and a half, reads the reply aloud, and listens again. It uses the model of [Dictate](#dictate) and the voices of [Read aloud](#read-aloud).

- **Questions are answered on the screen.** When Sophon asks whether it may run a command or change a file, the button's line says **Answer on the screen**. Saying "yes" does nothing.
- **It does not hear itself.** The microphone is off while Sophon works and reads.
- **Esc** stops the reading, and Sophon listens again. Otherwise Esc, or the button, ends the conversation; a reply that is under way goes on, and a second Esc stops it.
- **It ends by itself** when nobody speaks for 2 minutes, when no reply comes or it fails, and when you open another chat. What could not be sent is put into the message box.
- **Attached files** go with the next thing you say.
- **Your words are sent as they were understood,** without a look at them first. Use Dictate where each word matters.

## Files of the project

Type `@` and a part of a name to get the project's files that match. The arrow keys choose, Enter or Tab takes one, Esc closes the list. The text of the file goes with the message, as with an attached text file. Files that git ignores are not suggested, but you can write out their names. A name with a space cannot be written this way: attach the file instead.

A name is looked for in the open project first, and a name without a folder also in all its folders; then in Sophon's own folder, where Sophon was started, and in your vault. When a name with a folder is found nowhere, a file of that name in another folder is taken.

### Look at a file

A file name in the chat opens the file: in the line of a tool that read or changed it, under Changes in Details, and in a reply when the model writes it as code, such as `src/app.py:12`, which opens at that line. The end of a path is enough when only one file of the project has it.

You see source text with line numbers, the text of a PDF, an Office file, an e-book or a notebook, or a picture. Long files come in parts; one opened at a line starts with the part that has it, and **Show from the start** goes to its beginning. **Mention in the message** puts the name into the message box. Nothing can be changed here. Files outside the project and `.env` files are not shown, and keys are masked.

## Settings

**Settings** at the bottom left, or Cmd+, (Ctrl+, on Windows and Linux). They count for every chat of the app, also the open ones.

- **General.** Whether Enter sends a message, or Cmd+Enter (Ctrl+Enter) does and Enter starts a new line. And whether Sophon [tells you](#when-another-window-is-in-front) that a chat is ready.
- **Instructions.** Your own text for every chat, such as "Answer in German, and keep it short". It goes with each message, up to 8,000 characters, and counts from the next one. It is kept in `~/.sophon/instructions.md`, and the terminal uses the same file ([`/instructions`](setup.md#your-own-instructions)).
- **Keys.** Add, replace or remove the keys for GitHub, Hugging Face, OpenAI, Anthropic, Gemini and Obsidian. A key goes into the `.env` file that the page names, as with `/key` in the terminal. The page never gets a key back. GitHub and Hugging Face are asked whether a key is valid. A key that they refuse changes nothing; when they do not answer, the key is saved. No key is saved in a file that git does not ignore. A key that was set where Sophon was started is shown by the name of its variable and cannot be removed here.
- **Tools.** Which groups of tools the model can use, and what a group still needs. Commands are off until you switch them on here or with `SOPHON_SHELL_TOOLS=1`. A switch takes effect at the next tool call. It does not change what needs your permission.
- **About.** The version and where the settings are kept.

The switches and the send key are kept in `~/.sophon/app-preferences.json`, and a switch there wins over the same setting in `.env`. When that file lies in the open project or its workspace, it only switches tools off, because commands may write there. With Full access a command that you allow can write any file, this one too. The terminal does not read it.

## When another window is in front

Sophon tells you when a reply is ready or a chat waits for your answer, also in a chat that is not open:

- **App on macOS:** the icon in the Dock jumps once and shows how many chats want you. On Windows the entry in the taskbar flashes. On Linux the desktop shows a message, if `notify-send` is installed.
- **Browser:** a message with the name of the chat, once you have switched it on in the settings and the browser has your permission.

The title of the page shows how many chats want you. Nothing of the reply is shown. A chat that you gave no name is called after your first message, so a browser's message shows the start of that. A page in the background can notice it up to a minute late. **Tell me when Sophon is ready** in the settings turns it off.

## Model, access and AGENTS.md

The names below the message box are menus. They change this chat from the next message on, and the chats that open later. Chats that are open already keep theirs.

- **Model.** The models that Ollama and LM Studio have now. The chat goes on with the new model; nothing is cleared. The choice is kept in `~/.sophon/app-settings.json` for the next start, unless `--model` or `--preset` names one. Models of OpenAI, Anthropic and Google show too when their key is saved, in [Settings](#settings) or with `/key openai` in the terminal. Choosing one asks first, because the whole chat then goes to that provider and costs money. It is the same switch as `/energy api`, with the same spending caps, it counts for this chat only, and it is not kept: new chats start local. At a cap the app stops instead of asking. A reply that you stop is not counted, though the provider may charge for it.
- **Thinking.** How hard the model thinks, for models that offer it: off or on, or levels from minimal to maximum. Less thinking answers sooner. Default is the model's own setting.
- **Context.** How many tokens of the chat the model can see at once, up to what the model takes. Sophon also shortens long chats by this size. More context needs more memory. Default leaves it to Ollama. Ollama loads the model again for another size, so the next reply starts later. LM Studio sets the size itself when it loads a model, so there is no choice here. The ring beside the Send button shows how much of it the last reply used, as the model server counted it, such as `123k/256k`. It turns amber at 70% and red at 90%, and a click opens or closes Details. A `~` before the size means that Sophon guesses it: the model is not loaded yet, or the server does not say (LM Studio and cloud models). The ring gives no alarm then. `/tokens` in the terminal shows an estimate by section.
- **Access.** Read only, Project only, Full access, and the sandboxes that the project defines. The choice lasts until Sophon closes: it is not kept in a file, because a command could change that file. The VM needs `/sandbox vm` in the terminal. A sandbox that the project locks to the model cannot be changed here. When a sandbox you chose no longer exists, new chats can only read.
- **AGENTS.md.** When the project has one that you have not trusted, a bar above the message box offers to show it. Sophon follows it only after you say so. As with `/rules trust`, the project's own skills and Sophon settings then apply too. Details shows the file again and can stop it.

While a turn runs, nothing can be changed. Thinking and context belong to one model and are kept with it in `~/.sophon/app-settings.json`. In the terminal `/model`, `/thinking`, `/context`, `/sandbox` and `/rules` change the same things for the running chat; the terminal does not read or write that file. In Orca, new chats start with what it holds.

## Review

The Review tab shows what changed, in one column or side by side, and asks the model to review it.

- **What is shown.** At most 5 MB, 500 files and 30 000 lines; the page says when there is more. Uncommitted changes (with new files that git does not ignore), this branch against the main branch, or an open pull request of the project's repo on GitHub. The name at the top left is the menu. GitHub is asked only when you choose pull requests there. Sophon uses `SOPHON_GITHUB_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN` from the environment or `.env`, else the login of the GitHub CLI (`gh auth login`).
- **Review with Sophon** sends the change to this chat's model and goes to the chat. What you type in the message box first tells it what to look at in particular. The change takes at most half of the model's context: code goes in first, then tests, then documents, and the chat says how many files did not fit. A larger context or a smaller change helps.
- Nothing is written: no file changes, no comment on GitHub. Private keys, bearer tokens and keys that start like those of GitHub, OpenAI, Anthropic or Hugging Face are masked; other secrets are not recognized. Of a private key only the key's characters are hidden, and code around it stays visible. A long name or path next to a key's marks can look like a part of it, so look at the file when `[redacted]` stands in code. A key that is wrapped in an unusual way can still show. A pull request can come from a stranger, so the model is told to treat it as data, hidden characters in it are written out, and an `@name` in it attaches no file (nor does one in what you type for a review); with **Read only** access its commands cannot write files either.

In the terminal: `/review`, `/review branch` and `/review pr 12` ask the model. `sophon-cli review [changes | branch | pr 12] [--patch] [--uses] [--steps]` only shows what changed, with `--uses` [what uses it](code-map.md#what-a-change-can-break), and with `--steps` [block by block](code-map.md#a-change-block-by-block), what can break most first.

## Map

The Map tab shows the project's code as a city that you can turn. Folders are districts and files are blocks: the ground is the lines, the height the commits of the last 12 months, and the color the complexity. [Code map](code-map.md) says how these are counted.

- **Look around.** Drag to turn, scroll to zoom, and drag with Shift to move. With the keyboard, the arrow keys turn and `+` and `-` zoom. From above shows the ground like a plan; choose it again to go back to the first view.
- **Look at first** lists the 40 files that are complex and change often, in the order of `sophon-cli map`. Choose a file there or in the city to mark it and see its numbers. **Ask about this file** writes a question into the message box; nothing is sent until you send it. An `@` in the file's name attaches nothing.
- **Show changes** lights up the files of a change: what is not committed, this branch, or an open pull request, as in Review. The other files turn gray and see-through, so that no tower hides a change. Click a changed file, in the city or in the list, for its diff in Review. **Show on the map** in Review goes the other way. Files that the city does not show, such as documents and files that only the pull request has, stand in the list in gray. A renamed file lights up under the name it has here. Your local changes are read again each time you open the tab, a pull request when you choose Refresh.
- **What a change can break.** With changes lit, the files that use the changed Python code light up in yellow, and the files that use those in a darker yellow. Thin lines run from each user to the changed file, with a dot at that end; point at a file or choose it to see only its own. At most 120 lines show at once, from the first 20 uses in each file. The list goes on with who uses what (**Uses what changed**, **Tests that use it**), with unchanged code in the changed files that uses the change, and with changed functions that no test leads to. Choose a file and **Ask if the change breaks it** writes the question into the message box. Only Python is followed and some calls through objects are missed, so "nothing found" does not mean that nothing breaks. [Code map](code-map.md#what-a-change-can-break) says how it works; `sophon-cli review --uses` lists the uses in the terminal.
- **Inside a file.** Choose a Python file and **Look inside**, or choose **Inside** beside a changed file. Its functions become a city: a class with methods is a district, the ground is the lines, the height how many places in the project use the function, tests included, and the color the complexity. With changes lit, new and changed functions are orange and those that use them yellow. Lines run from each function to what it uses in the file. The list beside it names what is new, changed and removed, functions that no test leads to, the most complex first, and the most used. Choose a function to see who uses it; choosing a user in another file opens that file. The card asks Sophon about the function or shows the diff. **City** or Escape goes back; while a reply is running, that Escape does not stop it, except in the message box. `sophon-cli map FILE.py` prints the same as a table; [Code map](code-map.md#inside-a-file) says what is counted.
- **Folders.** The button beside **Show changes** shows which folders use which. Every block is a folder: the ground is its files, the height how often the others use it, and what the others stand on is in front. Lines run from each folder to what it uses, with a dot at that end. Yellow ones go against the way of the others and close a circle. With changes lit, folders with changed files are orange, and a use against the way that the change adds is red and stands first in the list, wherever in the project it is. Choose a folder to see what it uses and who uses it, and **Open this folder** to go into it. Choose a use to see the code it comes from; choosing a place there opens the file. Back or Escape goes up again and then to the city. `sophon-cli map --folders` prints the same; [Code map](code-map.md#folders) says how it is decided.
- **Step by step.** With changes lit, this button takes you through the change one block at a time, what can break most first; Review has the same button. A block is a function, or a whole file where Sophon cannot split it. The panel below the city shows its lines, what uses it and whether a test leads to it. Its file has a white edge in the city, what uses it is yellow, and files you are done with turn blue. **Seen, next** ticks a block off and goes to the next one you have not seen; you can also choose any block in the list, or a file in the city. **Look inside** opens the file at the function, and Back returns to the same block. Write a note where something is not right, and Enter goes on; **Hand over** writes all notes with their places into the message box, as one task. **Ask what can go wrong** asks about the block that shows. Nothing is sent until you send it. The ticks and notes stay until you reload the page or open another project. When the change is read again, a block whose lines changed is no longer ticked off, and its note stays. A note on a block that is no longer in the change stands at the end of the list, where you can change it or empty it. In a small window the panel takes the place of the city, and in a very small one that of the list too. `sophon-cli review --steps` prints the same list; [Code map](code-map.md#a-change-block-by-block) says how the order is decided.
- **What to improve.** The button beside **Folders** lists what is hard to change: complicated functions and large files, those that change often first, and uses between folders that go against the others. The files with something in the list light up in orange. Choose a finding for its numbers. **Look inside** opens the file at the function, **Show the folders** the folders with that use, and Back leads to the list again. **Hand to Sophon** writes a task into the message box that asks for a plan before any edit; nothing is sent until you send it. The list is the same with and without changes lit. `sophon-cli map --improve` prints it; [Code map](code-map.md#what-to-improve) says how it is counted.
- **Sophon at work.** The button beside **What to improve** lights up the files that Sophon reads and edits in the open chat, while it works: yellow is in use now, orange is edited or has a proposed edit, blue is read, and the file used last has a white edge while Sophon works. Thin lines follow its last steps from file to file. The list beside the city says how often each file was read or edited, and which edits were only proposed or not done. Choose a file for **Look at the file**, **Look inside** and **Ask about this file**. A message that you send from here leaves this view open; the top of the page says when Sophon needs your answer in the chat. It shows the whole chat, also after a restart. What a command reads or writes is not known here, and a new file joins the city when you choose Refresh. In the terminal, the lines above a reply name the same files.
- The code is read when you open the tab for the first time, up to a minute for a very large project (longer when another chat reads one too), and again when you choose Refresh. The project must be in a git checkout. The 3,000 largest files are drawn. Nothing leaves the machine, except that a pull request is asked for at GitHub.

In the terminal: `sophon-cli map` prints the same numbers, and `sophon-cli review pr 12` lists the files that a change touches.

## Saved chats

A chat is saved from its first message on, by `serve` and by the app. It is in the list again after a restart and goes on where it stopped: the transcript shows, and the model remembers what it knew. The list holds the chats of the project you are in. Point at a chat to rename or delete it.

- **Where.** One folder for each chat in `data/chats/` of the Sophon checkout (on WSL with a checkout on the Windows side, `~/.cache/sophon/chats/`). Nothing leaves the machine. Secrets are masked in these files, except in the files you attached: those are kept as they are. The memory of past chats (`data/memory/memory.db`) keeps your messages as you typed them, as it does for the terminal, so the model can still know a key from there.
- **Delete** removes the folder, the chat's [event logs](event-log.md) in the default log folder, and what the memory of past chats holds of it: turns, summaries, notes and sound clips. Facts that you promoted from it stay. Close the chat in the app before you delete it from the terminal. With `--memory-session` all chats share one memory, and that memory stays. `sophon-cli chats delete` looks in the default memory file, not in one named by `--memory-db`.
- **After a crash** the transcript lacks at most the reply or command output that was in progress, and the turn shows as interrupted (`run.end` with status `closed`; an open approval gets a `deny` from source `closed`). The model remembers the turns that ended. When you quit in the middle of a turn, it also remembers your message.
- **At most 8 chats are open at once.** The one that was not opened or used for the longest time closes when another one opens. It stays in the list.
- A reopened chat uses the model and the access level chosen last. Do not work in the same chat from two servers at once.
- `SOPHON_SAVE_CHATS=0` turns saving off. Chats that were saved before then do not show. Delete then only closes a chat; the memory of past chats keeps its turns.

From the terminal: `sophon-cli chats list`, `sophon-cli chats search WORDS`, `sophon-cli chats rename ID "New title"`, `sophon-cli chats delete ID`.

### Search

The field above the list searches the titles of this project's chats, what you wrote and what Sophon answered (Cmd+K on macOS, else Ctrl+K). A chat is found when one message, or its title, has all the words; capitals do not matter. A click opens the chat at the newest such message. Esc empties the field and brings the list back.

What tools read or printed is not searched, nor is the text of attached files. Sophon keeps no index: it reads the chats anew, the last used first, for 3 seconds at most, and says when there may be more. Of a very long chat it searches the newest part, the one that the page shows, and of a message the first 16,000 characters, because no more of it is kept.

## Limits in this version

- Of the terminal's slash commands, the page has only [the ones it lists](#commands-and-skills).
- The inspector's context-by-section numbers come from the last finished turn, not a live count.
- The approval prompt and the Textual app are unchanged; the terminal still answers its own approvals, and its edits still wait in Review for `/assist accept`.
