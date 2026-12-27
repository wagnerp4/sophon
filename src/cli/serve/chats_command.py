"""`sophon-cli chats`: the saved chats of this project, without the app."""

from __future__ import annotations

import click

from cli.serve.saved_chats import ChatFolder, clean_title, default_chat_folder


def _folder() -> ChatFolder:
    folder = default_chat_folder()
    if folder is None:
        raise click.ClickException("chats are not saved: SOPHON_SAVE_CHATS is off")
    return folder


@click.group("chats", context_settings={"help_option_names": ["-h", "--help"]})
def chats_command() -> None:
    """List, rename and delete the chats that the app and serve saved for this project."""


@chats_command.command("list")
def list_chats() -> None:
    """Show the chats, the newest first: id, last change, turns, title."""
    metas = sorted(_folder().all(), key=lambda meta: meta.updated_at, reverse=True)
    for meta in metas:
        click.echo(
            f"{meta.id}  {clean_title(meta.updated_at)[:16]:16}  {meta.turns:4}  {meta.title}"
        )
    if not metas:
        click.echo("no saved chats in this project")


@chats_command.command("rename")
@click.argument("chat_id")
@click.argument("title")
def rename_chat(chat_id: str, title: str) -> None:
    """Give a chat another title."""
    found, title = _folder().find(chat_id), clean_title(title)
    if found is None or not title:
        raise click.ClickException("no such chat" if title else "the title is empty")
    chat, meta = found
    meta.title = title
    if not chat.save(meta):
        raise SystemExit(1)


@chats_command.command("delete")
@click.argument("chat_id")
@click.option("--yes", is_flag=True, help="Do not ask.")
def delete_chat(chat_id: str, yes: bool) -> None:
    """Remove a chat, its event logs and what the memory holds of it. Close it in the app first."""
    folder = _folder()
    found = folder.find(chat_id)
    if found is None:
        raise click.ClickException("no such chat")
    chat, meta = found
    if not yes:
        click.confirm(f"Delete {meta.title!r}?", abort=True)
    try:
        folder.delete(chat, meta.project_root)
    except OSError as exc:
        raise click.ClickException(f"it could not be removed: {exc}") from exc
