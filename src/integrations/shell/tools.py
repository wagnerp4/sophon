from __future__ import annotations

from pathlib import Path
from typing import Any

from integrations.shell.refusal import classify
from integrations.shell.runner import ShellSession, shell_tools_enabled, truncate_output

SHELL_PWD = "shell_pwd"
SHELL_CD = "shell_cd"
SHELL_LS = "shell_ls"
SHELL_READ = "shell_read"
SHELL_EXEC = "shell_exec"

SHELL_TOOL_NAMES = frozenset({SHELL_PWD, SHELL_CD, SHELL_LS, SHELL_READ, SHELL_EXEC})

SHELL_PWD_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SHELL_PWD,
        "description": "Return the current working directory for shell/workspace tools.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}

SHELL_CD_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SHELL_CD,
        "description": (
            "Change the working directory used by shell tools. "
            "Relative paths are resolved against the current cwd. "
            "Empty path goes to the user home directory."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or relative directory path.",
                },
            },
            "additionalProperties": False,
        },
    },
}

SHELL_LS_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SHELL_LS,
        "description": (
            "List files and directories in a path (default: current working directory). "
            "Prefer this over shell_exec for directory listing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory path relative to cwd or absolute.",
                },
            },
            "additionalProperties": False,
        },
    },
}

SHELL_READ_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SHELL_READ,
        "description": (
            "Read a text file from disk (truncated). Prefer this over shell_exec for reading files."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path relative to cwd or absolute.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
}

SHELL_EXEC_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SHELL_EXEC,
        "description": (
            "Run a shell command in the current working directory. "
            "On Windows the command is PowerShell and is passed encoded so quotes survive. "
            "Do not use this to create GitHub repositories. Use github_create. "
            "Use shell_cd for directory changes instead of cd when possible."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Shell command to execute.",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
}

# Task mode has no editor tool, so a file is written through the shell. Both lines are in the
# task prompts: they name the two write failures the Nemotron baseline hit most often.
TASK_WRITE_TIP = (
    (
        "To write a multi-line file, use cat > path <<'EOF' and end the content with a line that "
        "holds only EOF; echo and printf do not turn \\n into a newline."
    ),
    (
        "sed -i and perl -i need a temp file, so at the project root they work only when new entries "
        "are allowed there; otherwise overwrite the existing file in place with cat > instead."
    ),
)

SHELL_TOOL_SYSTEM_HINT = (
    "You can navigate the workspace with shell_pwd, shell_cd, shell_ls, shell_read, and shell_exec. "
    "shell_exec runs in the project workspace and needs user approval unless the command prefix is allow-listed. "
    "Prefer shell_ls/shell_read over shell_exec for browsing files. "
    "Do not write source files with the shell. Use editor_propose_edit. "
    "Do not create or push GitHub repositories with the shell. Use github_status, github_repos, github_repo, and github_create. "
    "On Windows, use PowerShell command syntax."
)


def shell_chat_tools() -> list[dict[str, Any]]:
    if not shell_tools_enabled():
        return []
    return [SHELL_PWD_TOOL, SHELL_CD_TOOL, SHELL_LS_TOOL, SHELL_READ_TOOL, SHELL_EXEC_TOOL]


def execute_shell_tool(
    session: ShellSession, name: str, arguments: dict[str, Any], *, human: bool = False
) -> str:
    """Run one shell tool. human: the call was typed in the human's own shell mode, not by a model.

    A sandbox refusal gets one harness line naming its rule and the working alternative, and the
    refusal is left on session.last_refusal for the tool loop's refusal guard.
    """
    session.last_refusal = None
    result = _execute_shell_tool(session, name, arguments, human=human)
    if name == SHELL_READ and (what := _not_text(result, str(arguments.get("path") or ""))):
        return f"error: this file is {what}"
    if human:
        return result
    refusal = classify(
        result,
        mode=str(getattr(session, "sandbox_mode", "full") or "full"),
        workspace=Path(getattr(session, "sandbox_workspace", None) or session.cwd),
        cwd=session.cwd,
        command=str(arguments.get("command") or "") if name == SHELL_EXEC else "",
        root_create=bool(getattr(session, "root_create_in_effect", False)),
    )
    if refusal is None:
        return result
    session.last_refusal = refusal
    return f"{result}\n{refusal.line()}"


def _not_text(result: str, path: str) -> str:
    """What a file is whose content says nothing to a model, or "" for text."""
    reader = "editor_read, where it is offered, reads its text."
    if result.startswith("%PDF-"):
        return f"a PDF, not text. {reader}"
    if result.startswith("PK\x03\x04"):
        if path.lower().endswith(".epub"):
            return f"an e-book, not text. {reader}"
        office = path.lower().endswith((".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm"))
        return f"an Office file, not text. {reader}" if office else "a ZIP archive, not text"
    return "binary, not text" if "\0" in result[:8192] else ""


def _execute_shell_tool(
    session: ShellSession, name: str, arguments: dict[str, Any], *, human: bool = False
) -> str:
    from integrations.shell import executor

    if executor.is_confined(session) and name in (SHELL_PWD, SHELL_CD, SHELL_LS, SHELL_READ):
        path = arguments.get("path")
        if name == SHELL_PWD:
            return executor.confined_pwd(session)
        if name == SHELL_CD:
            ok, msg = executor.confined_cd(session, None if path is None else str(path))
            return msg if ok else f"error: {msg}"
        if name == SHELL_LS:
            return executor.confined_ls(session, str(path or ""))
        if not str(path or "").strip():
            return "error: path is required"
        return executor.confined_read(session, str(path))
    if name == SHELL_PWD:
        return str(session.cwd.resolve())
    if name == SHELL_CD:
        path = arguments.get("path")
        path_s = None if path is None else str(path)
        ok, msg = session.change_directory(path_s)
        return msg if ok else f"error: {msg}"
    if name == SHELL_LS:
        path = str(arguments.get("path") or "").strip()
        target = session.resolve_path(path or ".")
        if not target.exists():
            return f"error: path not found: {target}"
        if not target.is_dir():
            return f"error: not a directory: {target}"
        entries: list[str] = []
        try:
            for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                suffix = "/" if child.is_dir() else ""
                entries.append(f"{child.name}{suffix}")
        except OSError as exc:
            return f"error: {exc}"
        return truncate_output("\n".join(entries) if entries else "(empty)")
    if name == SHELL_READ:
        path = str(arguments.get("path") or "").strip()
        if not path:
            return "error: path is required"
        target = session.resolve_path(path)
        if not target.is_file():
            return f"error: not a file: {target}"
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"error: {exc}"
        return truncate_output(text)
    if name == SHELL_EXEC:
        command = str(arguments.get("command") or "").strip()
        if not command:
            return "error: command is required"
        guard = None if human else _policy_guard(session)
        root = None if human else _root_guard(session)
        try:
            result = session.run(command)
        finally:  # a command that raises may still have written the files
            reverted = "\n".join(
                part
                for part in (
                    guard.revert_changes() if guard is not None else "",
                    root.revert_changes() if root is not None else "",
                )
                if part
            )
        body = result.output.strip() or f"(exit {result.exit_code})"
        exit_note = f"(exit {result.exit_code})"
        if result.exit_code != 0 and not result.handled_as_cd and exit_note not in body:
            body = f"{body}\n{exit_note}"
        return f"{body}\n{reverted}" if reverted else body
    return f"error: unknown shell tool {name!r}"


def _policy_guard(session: ShellSession):
    """The guard for a model's command. None where the profile already keeps the files read-only."""
    from harness.policy import project_policy_paths, user_policy_paths
    from harness.policy_guard import PolicyGuard

    mode = str(getattr(session, "sandbox_mode", "full") or "full")
    install = session.install_policy_root
    installed = project_policy_paths(install) if install is not None else ()
    if mode == "workspace-write" and install is not None:
        # The OS keeps the opened folder's own policy read-only, but not one further down in it.
        workspace = Path(session.sandbox_workspace or session.cwd).resolve()
        return PolicyGuard(installed) if install.resolve().is_relative_to(workspace) else None
    if mode != "full":
        return None  # read-only, workspace-write and vm: the OS or the VM holds the host files
    root = session.policy_root or session.cwd
    return PolicyGuard((*project_policy_paths(root), *installed, *user_policy_paths()))


def _root_guard(session: ShellSession):
    """The guard for protected names a workspace-write command leaves at the root. None elsewhere."""
    from integrations.shell.root_guard import RootGuard

    if str(getattr(session, "sandbox_mode", "full") or "full") != "workspace-write":
        return None  # read-only and vm keep the root read-only; full is PR #74's guard
    return RootGuard(Path(getattr(session, "sandbox_workspace", None) or session.cwd))


def ensure_shell_session(cwd: Path | None = None) -> ShellSession:
    root = cwd if cwd is not None else Path.cwd()
    return ShellSession(cwd=Path(root).resolve())
