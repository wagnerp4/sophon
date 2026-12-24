"""`sophon-cli hooks`: show and approve the repo's project hooks (HOOK-5), as `/hooks` does in chat."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from cli.hooks_commands import approve, status_lines

_CONTEXT = {"help_option_names": ["-h", "--help"]}


@click.group("hooks", context_settings=_CONTEXT)
def hooks_group() -> None:
    """Show and approve the repo's project hooks (see docs/hooks.md)."""


_repo_option = click.option(
    "--repo",
    type=click.Path(path_type=Path, file_okay=False),
    default=Path("."),
    show_default=True,
    help="Directory whose .sophon/hooks.yaml to show or approve (a run's --workdir).",
)


@hooks_group.command("status", context_settings=_CONTEXT)
@_repo_option
def status_command(repo: Path) -> None:
    """Which project hooks are approved, and what changed since the last approval."""
    for line in status_lines(repo.resolve()):
        click.echo(line)


@hooks_group.command("approve", context_settings=_CONTEXT)
@_repo_option
@click.option("--yes", is_flag=True, help="Approve without asking (for scripts).")
def approve_command(repo: Path, yes: bool) -> None:
    """Accept the repo's current project hooks. Each hook runs only after this."""
    root = repo.resolve()
    for line in status_lines(root):
        click.echo(line)
    if not yes:
        if not sys.stdin.isatty():
            raise click.ClickException(
                "approval asks first: run in a terminal, or pass --yes"
            )
        if not click.confirm("Approve the current project hooks?", default=False):
            raise click.ClickException("not approved")
    ok, message = approve(root)
    if not ok:
        raise click.ClickException(message)
    click.echo(message)
