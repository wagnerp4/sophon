"""The chat engine behind a serve session: the same session the terminal runs, with its io bound
to the browser.

Nothing here decides anything. Permission answers come back by id through the session's approval
registry, slash commands are refused by the app, and the settings shown are read from the engine.
The chat modules load lazily, so importing this file stays cheap.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from cli.approval_registry import ApprovalRegistry
from cli.serve.app_settings import AppSettings
from cli.serve.attachments import Attached
from cli.serve.bus import MESSAGE_EVENT, EventBus
from cli.serve.controls import (
    Choices,
    change,
    command_folders,
    options,
    rules_state,
    start_with,
    tuning_facts,
)
from cli.serve.file_names import FileNames
from cli.serve.last_message import CannotRepeat, LastMessage
from cli.serve.saved_chats import REWIND_EVENT
from cli.serve.sessions import EngineFactory
from cli.serve.skill_tasks import COMMAND

NOTE_EVENT = "chat.note"
_ONE_MAP = threading.Lock()  # reading a large project keeps a processor busy for up to a minute


def chat_engine_factory(
    params: object, choices: Choices | None = None, settings: AppSettings | None = None
) -> EngineFactory:
    """A factory that builds a chat session from params (a ChatCliParams) for each new session.

    The session works in the project of the process's current folder, read when it is created: the
    double-click app changes there once the user has picked a folder. choices: what the user picks
    in one chat, for the ones that start later. settings: those of the app, for all of them."""
    choices = choices or Choices()
    named = getattr(params, "model", None)
    if named or getattr(params, "preset", None):
        choices.forget_kept()

    def factory(bus: EventBus, approvals: ApprovalRegistry) -> ChatSessionEngine:
        from cli.chat import prepare_chat_session_or_shell
        from cli.chat_events import event_listeners, events_of
        from cli.host.open_project import project_root_for

        # The listener is attached inside the block, so the session's events reach the bus
        # whether or not SOPHON_EVENT_LOG writes a file.
        # The memory keeps a chat's turns under the chat's id, so deleting the chat finds them.
        opened = replace(  # type: ignore[type-var]
            params,
            project_root=project_root_for(Path.cwd()),
            memory_session=params.memory_session or bus.chat_id or None,  # type: ignore[attr-defined]
        )
        with event_listeners(bus.publish):
            state = prepare_chat_session_or_shell(opened)  # type: ignore[arg-type]
        events = events_of(state)
        if events is not None:
            events.log.set_live_listener(bus.publish_live)
        state.approvals = approvals
        notes = _NoteSink()
        state.io = serve_io(notes)
        notes.state = state
        if settings is not None:
            settings.start(*command_folders(state))
        note = start_with(state, choices, named)
        if note:
            notes(note)
        return ChatSessionEngine(state, choices, bus)

    return factory


def _shown_files(files: Sequence[Attached]) -> dict[str, Any]:
    keys = ("name", "size", "kind")
    return {"files": [{key: file.shown()[key] for key in keys} for file in files]} if files else {}


def _with_files(state: Any, text: str, files: Sequence[Attached]) -> str:
    """The message with what is in its files. Images go along with it, for a model that takes them."""
    from cli.tui.paste_drop import build_message_with_attachments

    if not files:
        return text
    state.pending_images.extend(str(file.path) for file in files if file.kind == "image")
    others = [file.path for file in files if file.kind != "image"]
    if not others:
        return text or "Please look at the attached image."
    return build_message_with_attachments(text, others)


class _NoteSink:
    """Where the engine's plain status lines go: into the session's event stream as chat.note."""

    def __init__(self) -> None:
        self.state: object | None = None

    def __call__(self, text: str) -> None:
        from cli.chat_events import events_of

        events = events_of(self.state) if self.state is not None else None
        if events is None:
            print(text, file=sys.stderr, flush=True)
            return
        events.log.emit(NOTE_EVENT, data={"text": text})


def serve_io(emit: Callable[[str], None]) -> Any:
    """The ChatIo of a browser session. Prompts that would read the terminal are answered 'no'."""
    from cli.session_io import ChatIo

    def ignore(*_args: object, **_kwargs: object) -> None:
        return None

    def no_choice(*_args: object) -> None:
        return None

    return ChatIo(
        emit=emit,
        on_assistant=ignore,
        on_clear=ignore,
        on_step=ignore,
        on_heartbeat_end=ignore,
        # The browser answers approvals by id; the engine waits on the registry for that answer.
        on_approval=ignore,
        on_choice=lambda _title, _options, _timeout: no_choice(),
        on_pick_model=lambda _title: None,
        on_setup_choice=lambda _text: "",
        takes_commands=False,
        asks_for_edits=True,
    )


def _git_branch(root: str) -> str | None:
    """The branch checked out in root, or None when it is not a git checkout."""
    if not root:
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", root, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    name = proc.stdout.strip()
    return name if proc.returncode == 0 and name else None


class ChatSessionEngine:
    """Runs turns and reports facts for one chat session. Satisfies cli.serve.sessions.SessionEngine."""

    def __init__(
        self, state: object, choices: Choices | None = None, bus: EventBus | None = None
    ) -> None:
        self._state = state
        self._bus = bus
        self._last = LastMessage(state)
        self._ran = False
        self._choices = choices or Choices()
        self._abilities: dict[str, Any] = {}
        self._change: Any = None  # the one shown last
        self._code: Any = None  # what was parsed of the project
        self._file_names = FileNames()

    def begin_turn(self) -> None:
        self._state.turn_cancel.clear()  # type: ignore[attr-defined]

    def review(self, source: str) -> dict[str, Any]:
        """What changed, for the Review view. Raises DiffError."""
        self._change = change = self._take(source)
        return change.shown

    def steps(self, source: str) -> dict[str, Any]:
        """A change block by block, for a guided review in the Map view. Raises DiffError."""
        from cli.code_steps import as_data, steps_of
        from cli.review import parse_source

        change = self._change
        if change is None or change.source != parse_source(source):
            change = self._take(source)
        with self._parsed() as code:
            return as_data(steps_of(self._root(), change, code), change)

    def impact(self, source: str) -> dict[str, Any]:
        """What uses the functions that a change touches, for the Map view. Raises DiffError."""
        from cli.change_impact import as_data, impact

        change = self._diff(source)
        with self._parsed() as code:
            return as_data(impact(self._root(), change, code))

    def inside(self, path: str, source: str) -> dict[str, Any]:
        """The functions of one file, for the Map view. source: the change to show in it, or "".
        Raises DiffError."""
        from cli.code_inside import as_data, look_inside

        change = self._diff(source) if source else None
        with self._parsed() as code:
            return as_data(look_inside(self._root(), path, change, code))

    def folders(self, path: str, source: str) -> dict[str, Any]:
        """Which folders use which, for the Map view. path: from the top of the checkout, "." for
        the top itself, "" for where to start. source: as for inside(). Raises DiffError."""
        from cli.code_folders import as_data, look_at_folders, path_of

        change = self._diff(source) if source else None
        at = path_of(self._root()) if not path else "" if path == "." else path
        with self._parsed() as code:
            return as_data(look_at_folders(self._root(), at, change, code))

    def improve(self) -> dict[str, Any]:
        """What is hard to change in the project, for the Map view. Raises DiffError."""
        from cli.code_advice import advise, as_data

        with self._parsed() as code:
            return as_data(advise(self._root(), code=code))

    def _take(self, source: str) -> Any:
        from cli.code_steps import take
        from cli.review import parse_source, read

        return take(read(self._root(), parse_source(source)))

    def _diff(self, source: str) -> Any:
        """The one that the page shows, without asking GitHub again, or another one."""
        from cli.review import parse_source, read

        source = parse_source(source)
        change = self._change
        if change is not None and change.source == source:
            return change.python
        return read(self._root(), source).diff

    @contextmanager
    def _parsed(self) -> Iterator[Any]:
        """What was parsed of the project. One chat at a time reads code."""
        from cli.change_impact import Code
        from integrations.git_diff import DiffError

        if not _ONE_MAP.acquire(timeout=60):
            raise DiffError("other code is still being read; try again in a moment")
        try:
            self._code = self._code or Code()
            yield self._code
        finally:
            _ONE_MAP.release()

    def file_names(self, part: str) -> list[str]:
        """The project's files that an @name with this part can mean."""
        return self._file_names.find(self._root(), part)

    def view_file(self, name: str, part: int, line: int = 0) -> dict[str, Any]:
        """A file of the project for the page to show: a part, or the one with a line. Raises NoView."""
        from cli.serve.file_view import view_file

        root = self._root()
        return view_file(root, name, part, lambda end: self._file_names.ending(root, end), line)

    def pulls(self) -> list[dict[str, Any]]:
        """The open pull requests of the project on GitHub. Raises DiffError."""
        from cli.host.event_log import redact_value
        from integrations.github.pulls import open_pulls

        return [redact_value({**asdict(pull), "body": ""}) for pull in open_pulls(self._root())]

    def code_map(self) -> dict[str, Any]:
        """The numbers of the project's code files, for the Map view. Raises DiffError."""
        from cli.code_map import read_map
        from integrations.git_diff import DiffError

        if not _ONE_MAP.acquire(timeout=60):
            raise DiffError("another map is still being read; try again in a moment")
        try:
            found = read_map(self._root())
        finally:
            _ONE_MAP.release()
        files = [
            [file.path, file.lines, file.commits, file.complexity, file.estimated]
            for file in found.files
        ]
        return {
            "name": found.name,
            "folder": found.folder,
            "since": found.since,
            "cut": found.cut,
            "files": files,
        }

    def review_task(self, source: str, focus: str) -> tuple[str, str]:
        """The message that asks the model for a review, and what the chat shows for it."""
        from cli.chat import _context_length_for
        from cli.review import load, model_task, parse_source, shown_task

        found = load(self._root(), parse_source(source))
        window = _context_length_for(self._state)  # type: ignore[arg-type]
        task, left_out = model_task(found, window=window, focus=focus)
        return task, shown_task(found, left_out, focus)

    def skills(self) -> list[dict[str, str]]:
        """The skills that "/name" in the message box can mean."""
        from cli.serve.skill_tasks import skills_of

        return skills_of(self._state)

    def skill_task(self, name: str, rest: str) -> str:
        """The message for "/name rest". Raises NoSkill."""
        from cli.serve.skill_tasks import skill_task

        return skill_task(self._state, name, rest)

    def _root(self) -> Path:
        return Path(self._state.project_root)  # type: ignore[attr-defined]

    def run_turn(self, text: str, shown: str = "", files: Sequence[Attached] = ()) -> None:
        """shown: what the chat shows for a message that Sophon wrote. No @name in such a message
        attaches a file, because it can hold a stranger's text. files: what the user attached."""
        from cli.chat import prepare_user_message_text
        from cli.vision_commands import user_message

        state = self._state
        # A review: its text is not the user's, so there is nothing to edit.
        written = {"written": True} if shown and not COMMAND.match(shown) else {}
        data = {"text": shown or text, **_shown_files(files), **written}
        self._emit(MESSAGE_EVENT, data)
        waiting = list(getattr(state, "pending_images", None) or [])
        content = text if shown else prepare_user_message_text(state, text)  # type: ignore[arg-type]
        content = _with_files(state, content, files)
        self._answer(user_message(state, content), data, files, waiting)

    def check_again(self, number: int, *, same: bool) -> None:
        """Raise CannotRepeat unless this is the last message and it can be sent again: as it was, or
        with a new text."""
        last, record = self._bus.last_message() if self._bus is not None else (0, {})
        if not last or number != last:
            raise CannotRepeat("Only the last message can be sent again.")
        if not same and record.get("written"):
            raise CannotRepeat("Sophon wrote this message, so it cannot be edited.")
        self._last.check(number, record, same=same)

    def take_back(self, number: int) -> Callable[[str | None, str], None]:
        """Take the last message and its answer out of the chat. Returns what sends it again, with a
        new text or, for None, as it was; the second value is what the chat shows for the text."""
        record = dict(self._bus.last_message()[1]) if self._bus is not None else {}
        waiting = self._last.waiting(number)
        message, files = self._last.take_back(number)
        self._emit(REWIND_EVENT, {"to": number})

        def send(text: str | None, shown: str) -> None:
            if text is None:
                self._emit(MESSAGE_EVENT, record)
                self._answer(message, record, files, waiting)
                return
            if waiting:
                self._state.pending_images[:0] = waiting  # type: ignore[attr-defined]
            self.run_turn(text, shown, files)

        return send

    def _emit(self, kind: str, data: dict[str, Any]) -> None:
        """The event stream is the only record a browser has of what the user asked."""
        from cli.chat_events import events_of
        from cli.host.event_log import new_span_id

        events = events_of(self._state)
        if events is not None:
            events.log.emit(
                kind, span_id=new_span_id(), parent_span_id=events.run_span, data=data
            )

    def _answer(
        self,
        message: dict[str, Any],
        record: dict[str, Any],
        files: Sequence[Attached],
        waiting: list[str],
    ) -> None:
        """Have the model answer a message whose record is out."""
        from cli.chat import run_chat_generation

        self._ran = True
        state = self._state
        number = self._bus.last_message()[0] if self._bus is not None else 0
        self._last.sent(number, message, files, waiting)
        state.messages.append(message)  # type: ignore[attr-defined]
        state.turn_dropped = False  # type: ignore[attr-defined]
        try:
            run_chat_generation(state, keep_stop=True)  # type: ignore[arg-type]
        finally:
            if state.turn_dropped:  # type: ignore[attr-defined]
                self._last.dropped()
        kept = state.pending_images if files else []  # type: ignore[attr-defined]
        lost = [file.path.name for file in files if str(file.path) not in kept]
        if lost and state.turn_dropped:  # type: ignore[attr-defined]
            state.io.emit(f"(no answer, so attach again what you still need: {', '.join(lost)})")  # type: ignore[attr-defined]

    def pending_edit(self) -> Any:
        from cli.code_assist import ensure_assist

        pending = ensure_assist(self._state).pending
        edits = pending.file_list() if pending is not None else []
        return edits[0] if len(edits) == 1 else None

    def history(self) -> list[dict[str, Any]]:
        known = [
            {"role": item["role"], "content": item["content"]}
            for item in self._state.messages  # type: ignore[attr-defined]
            if item.get("role") in ("user", "assistant")
            and isinstance(item.get("content"), str)
        ]
        return self._last.marked(known)

    def restore(self, messages: list[dict[str, Any]]) -> None:
        state = self._state
        system = [m for m in state.messages if m.get("role") == "system"]  # type: ignore[attr-defined]
        state.messages = system + self._last.restored(messages)  # type: ignore[attr-defined]

    def interrupt(self) -> None:
        self._state.turn_cancel.set()  # type: ignore[attr-defined]

    def options(self) -> dict[str, Any]:
        return options(self._state)

    def change(self, kind: str, value: dict[str, Any]) -> None:
        note = change(self._state, self._choices, kind, value)
        events = self._state.events  # type: ignore[attr-defined]
        if note and events is not None:
            events.log.emit(NOTE_EVENT, data={"text": note})

    def facts(self) -> dict[str, Any]:
        from backend.energy.regime import ensure_energy
        from cli.chat_events import session_config
        from cli.hook_wiring import project_hooks_root
        from cli.hooks_commands import status_lines
        from harness import ensure_harness
        from harness.sandbox_profile import root_create_request

        state = self._state
        root = str(getattr(state, "project_root", "") or "")
        profile = ensure_harness(state).sandbox_profile  # for the model of now
        config = session_config(state)
        from cli.agent_runtime import vision_on

        root_allowed, root_explicit = root_create_request(profile)
        energy = ensure_energy(state)
        return {
            "backend": config["backend"],
            "model": config["model"],
            "sandbox_mode": config["sandbox_mode"],
            "sandbox_profile": config["sandbox_profile"],
            "network": None if profile is None else profile.net != "none",
            "root_create": {"allowed": root_allowed, "explicit": root_explicit},
            "energy": {"regime": energy.regime},
            "hooks": status_lines(project_hooks_root(state)),
            "project_root": root,
            "branch": _git_branch(root),
            "rules": rules_state(state),
            "images": vision_on(state),
            **tuning_facts(state, self._abilities),
        }

    def close(self) -> None:
        from cli.chat import close_chat_session

        if not self._ran:
            self.restore([])  # only looked at: its summary is in the memory already
        close_chat_session(self._state)  # type: ignore[arg-type]
