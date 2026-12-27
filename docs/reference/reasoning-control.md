# Reasoning control for local routes

Some local models reason before they answer, and on a small output limit the reasoning can use up
the whole reply before any tool call is made. This page records what the models and servers offer
to turn that off or cap it, and the two controls Sophon exposes.

## What was checked

- **Nemotron-3-Nano 4B** (`nvidia/NVIDIA-Nemotron-3-Nano-4B-BF16`): the model card says reasoning
  is switched with `enable_thinking=False` when the chat template is applied. It defaults to on. The
  `/think` and `/no_think` system-prompt directives are documented by NVIDIA for other Nemotron
  models, not for this 4B model, so Sophon does not use them.
- **llama.cpp `llama-server`**: `--reasoning-budget` (0 ends thinking at once, -1 is no limit) and
  `--reasoning-format` are server launch flags. They are not per-request fields, so a client cannot
  set them per route. Newer builds have changed the default behaviour, so check `--help` on the
  build in use.
- **Chat template arguments**: llama.cpp and vLLM accept `chat_template_kwargs` in the request body,
  which the template receives as `enable_thinking`.
- **LM Studio**: whether its OpenAI-compatible server passes `chat_template_kwargs` through is not
  confirmed. Check it with one request before relying on the switch.

## Choosing it in the chat

`/thinking` in the terminal, or the Thinking menu in the app, sets it for one model from the next
message on. The choices are the ones the model has: Ollama lists them, and OpenAI's reasoning
models take low, medium or high (sent as `reasoning_effort`). Without a choice nothing is sent.
Anthropic, Google and LM Studio models have no menu yet.

Checked with Ollama 0.40 and `gemma4:e4b`: the same sum took 166 tokens with the default and 3 with
thinking off.

## The LM Studio switch

`SOPHON_<ROUTE>_REASONING` sets `enable_thinking` for one route:

| Value | Request |
| --- | --- |
| unset, or `default` | Unchanged. No template argument is sent. This is the default. |
| `on` | `"chat_template_kwargs": {"enable_thinking": true}` |
| `off` | `"chat_template_kwargs": {"enable_thinking": false}` |

Any other value is refused with an error, as `SOPHON_TEXT_TOOL_CALLS` is. Only the LM Studio route
(`SOPHON_LMSTUDIO_REASONING`) reads it so far. Cloud routes do not send it.

No server-side budget is exposed. To cap reasoning, start llama.cpp with `--reasoning-budget` and
pick the value on the server.

## How to check a route

One request with the switch off should return an empty or short `reasoning` field, and a reply that
starts with the answer rather than a long chain of thought:

```sh
curl -s http://127.0.0.1:1234/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"nemotron-4b","max_tokens":256,"chat_template_kwargs":{"enable_thinking":false},
       "messages":[{"role":"user","content":"Say hi."}]}'
```

Run it again without `chat_template_kwargs`. If the two replies do not differ, the server ignores
the argument, and `SOPHON_LMSTUDIO_REASONING` has no effect on that server.

## How to measure it

The switch changes agent behaviour, so measure it with the agent eval, one run per setting, the same
model and the same `--max-new-tokens`:

```sh
SOPHON_LMSTUDIO_REASONING=off uv run sophon-cli eval-agent --model nemotron-4b --tasks smoke
uv run sophon-cli eval-agent --model nemotron-4b --tasks smoke   # unset: the default
```

The same runs can be made from the chat with `/eval agent smoke`. See [agent eval](agent-eval.md).

Compare the `truncated` count and the solved count. Nothing here was measured on a model; the
Nemotron runs in [the results](../results/nemotron-4b-rerun-and-terminus.md) are the baseline.
