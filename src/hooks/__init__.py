"""Hooks: user- and repo-configured commands that run at fixed points of the agent loop (phase 1).

Submodules: config (what is configured and trusted), contract (the JSON and exit-code rules),
runner (one process, sandboxed by the caller), engine (select, run, combine). The design is in
docs/direction/hooks.md; the user guide is docs/hooks.md. Nothing here imports cli or textual.
"""
