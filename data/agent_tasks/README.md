# agent_tasks

Task files for the agent task-suite eval. Each YAML file is one task: an instruction, the files
it starts from, a budget, and a checker that decides pass or fail from the resulting workdir.

Run the suite with `uv run sophon-cli eval-agent --model NAME`, or `/eval agent` in the chat.
The task format, the rules for checkers and the step-by-step guide to adding a task are in
[docs/reference/agent-eval.md](../../docs/reference/agent-eval.md).

The file name is the task id. `smoke: true` marks the subset that `--tasks smoke` runs.
