# Images in chat

The model can be sent images: files you attach, and what a tool's result shows. Code: `src/processing/vision/images.py`.

## Use

| Command | Does |
| --- | --- |
| `/image PATH...` | Attaches images to your next message. png, jpg, webp, gif, up to 3.75 MB each (Anthropic's 5 MB limit counts the base64 text) |
| `/image` | Lists what is waiting. `/image clear` empties it |
| `/vision [on\|off\|auto]` | Whether this model is sent images, and why |

A tool's executor can leave the files its result shows on the session (`tool_images`). The tool loop pins them as `/image` does, when the tool returns, and attaches them to that tool message, and the model sees them in the same round. The desktop VM's screenshot tools do that, and `editor_read`.

`/image` refuses, with the reason, a path it cannot look at (an unbalanced quote, an unknown `~user`, a name too long, a folder without permission), a file it cannot read, and a file whose first bytes are not the image type its name says. The session goes on.

`/image` reads each file once and records the hash of its bytes. A later call sends the file only if it still has those bytes, read without following a final link. A file that was edited, deleted or swapped for a link since, for example by a command in a confined shell, becomes a note instead. Images waiting for the next message are dropped whenever the conversation starts over: `/reset`, `/clear`, `/system`, and a backend or model switch. A turn that fails or is cancelled gives its images back.

## Files that the model opens

`editor_read` shows a model that takes images:

- **An image file** that is named in the chat or lies in the project. Also TIFF and BMP. The model gets a JPEG copy of at most 1,600 dots on its longer side, without what a photo says about where it was taken. A TIFF with several pages is shown page by page. A damaged image is refused with an error.
- **Scanned pages of a PDF**, those without text or with a few words on a large image. Up to 3 come with one answer, or fewer when `SOPHON_IMAGE_KEEP` is lower; the model asks for the next ones by page. Older ones become a note, so for a long scan it has to write down what it read.
- **Any page of a PDF** that it asks for with `picture=true`, for a chart or a drawing.

Pages and copies are made in a process of their own with a time limit; pages of a PDF need the `tui` extra. When drawing the pages takes longer than 20 seconds, the model gets the text alone, for which there are 20 more. Copies lie in a temporary folder that only you can read. Sophon removes it when it ends; if it is killed or its terminal window is closed, the folder stays until the system clears its temporary files. A cloud model is sent these pictures as it is sent the text of a file. Small print can be misread; check numbers that matter.

## Who gets images

| Backend | `auto` | Notes |
| --- | --- | --- |
| Local HF model | By model type: Gemma 4 yes, text-only models no | `/vision on` cannot force a text-only chat template |
| Local HF model on the MLX engine | No | Text only for now. `SOPHON_HF_ENGINE=torch` to send images to that model |
| Anthropic, OpenAI, Google | Yes | |
| LM Studio, Ollama | When the server says its model can see | Ollama says it with the capability `vision`, LM Studio with the type `vlm`. `/vision on` when the server does not say it |

A model that takes no images gets a note in place of each one, `[image not shown: desk.png (this model does not take images)]`, so it knows an image was there. The note carries the file name only, not the folder.

## Settings

| Variable | Default | Does |
| --- | --- | --- |
| `SOPHON_VISION` | `auto` | `on`, `off` or `auto`. `/vision` overrides it for the session, `/vision auto` included. `1`, `true` and `yes` mean `on`; anything else means `off` |
| `SOPHON_IMAGE_KEEP` | `3` | Images of tools and earlier messages sent with one call. Older ones become a note. The last ones that you sent are always kept, however many; `0` sends none at all |
| `SOPHON_IMAGE_TOKENS` | `560` | Tokens per image for Gemma 4: 70, 140, 280, 560 or 1120 |

## How it is built

A message carries its files under an `images` key next to its text. History, logs and memory keep seeing plain text. Each backend gets its own shape on the way out:

| Backend | Shape |
| --- | --- |
| HF | Image parts in the message content, as decoded pictures from the pinned bytes. Gemma 4's chat template takes them inside a tool result |
| OpenAI format (LM Studio, OpenAI, Google) | Data URLs. A tool message cannot hold one, so the images follow the tool results in one user message |
| Anthropic | Base64 image blocks in the same user turn as the tool results |
| Ollama | Base64 strings next to the text |

## Checked

Measured on the desktop-VM branch (#9) before the split, with the VM's screenshot tool. Gemma 4 12B, 4-bit, on the 3090 Ti through sophon's loader (PyTorch), 2026-11-30. Load 154 s from the Windows drive, 7.2 GiB.

- The model called `vm_screenshot` and got the 1280x800 screenshot inside the tool result.
- At 280, 560 and 1120 image tokens it said, each time, that two windows are open and the right one has focus. Both are correct.
- It did not quote the small terminal text correctly at any budget. For text, read it through the shell tools. Screenshots are for layout, focus and whether something is drawn at all.
- One run per budget, with sampling on, so this says what works, not how often.

The whole path, twice: sophon's tool loop, the real tool executor, the desktop VM, the same model. Asked to start the desktop, open a terminal and say what the screenshot shows:

| Run | What it did | What it said | True? |
| --- | --- | --- | --- |
| 1 | Pressed the keys right after starting the session, so they were lost | "The terminal has been successfully opened", plus the bar's workspace number and clock, correct to the second | No. The desktop was empty |
| 2 | Pressed the keys, ran `sleep 5`, took the screenshot | "A foot terminal, showing a prompt for the user sophon on the host sophon-desk" | Yes |

So the model reads what is on the screen and can still conclude wrongly from it. A check that matters should not rest on its reading alone.

Two faults in the local HF path showed up on the way and are fixed: 4-bit loading quantized Gemma 4's vision embedder, which then failed on the first image, and tool-call arguments went back to the chat template as a JSON string, which Gemma 4's template refuses.

Not run: the Anthropic, OpenAI, Google, LM Studio and Ollama paths against their servers. Their message shapes are covered by unit tests only.
