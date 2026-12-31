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
    """List, search, rename and delete the chats that the app and serve saved for this project."""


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


@chats_command.command("search")
@click.argument("words", nargs=-1, required=True)
def search_chats(words: tuple[str, ...]) -> None:
    """Show the chats with a message or a title that has all the words: id, title, and the message."""
    from cli.serve.chat_search import MIN_CHARS, saved_source, search

    if len(" ".join(words).strip()) < MIN_CHARS:
        raise click.ClickException(f"type at least {MIN_CHARS} characters")

    folder = _folder()
    metas = sorted(folder.all(), key=lambda meta: meta.updated_at, reverse=True)
    found = search(" ".join(words), [saved_source(folder.chat(meta.id), meta) for meta in metas])
    for chat in found["chats"]:
        click.echo(f"{chat['id']}  {chat['title']}")
        if chat["message"] is not None:
            who = "you" if chat["message"]["who"] == "you" else "Sophon"
            click.echo(f"    {who}: {chat['message']['text']}")
    if not found["chats"]:
        click.echo("nothing found")
    if found["cut"]:
        click.echo("there may be more: use more words")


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
        folder.delete(chat)
    except OSError as exc:
        raise click.ClickException(f"it could not be removed: {exc}") from exc
