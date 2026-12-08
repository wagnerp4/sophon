"""The macOS Seatbelt profile for a confined shell command, run with /usr/bin/sandbox-exec.

Pure: the caller resolves the paths. They go to sandbox-exec as parameters (-D NAME=VALUE) and
the profile only names the parameters, so no folder name can add, end or change a rule.

The profile mirrors the Linux layers: reads from an allow-list, writes only in the workspace in
workspace-write (never in .git, .sophon and the other policy folders), .env files hidden, no
network of any kind, no Mach services but launchd's bootstrap (so no AppleEvents, clipboard or
keychain), and signals only to processes in the same sandbox. Later rules win over earlier ones
in a profile, so the denials come after the grants they cut into.

Not closed here: sysctl's KERN_PROCARGS2 shows the start-up argv and environment of every
process of the user, and Seatbelt does not gate it.
"""

from __future__ import annotations

# On the sealed system volume: nothing a confined command does can replace it.
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Readable, never writable. System code and data, the Xcode tools, Homebrew and MacPorts.
READ_ROOTS = (
    "/usr",
    "/bin",
    "/sbin",
    "/System",
    "/Library/Developer/CommandLineTools",
    "/Library/Frameworks",
    "/Applications/Xcode.app",
    "/opt/homebrew",
    "/opt/local",
    "/private/etc",
    "/private/var/db/timezone",
    "/private/var/select",  # /bin/sh picks its shell here
    "/private/var/db/xcode_select_link",  # /usr/bin/git and the other Xcode shims follow it
)
# Under the read roots, but the user's data: Homebrew's and MacPorts' databases and dumps.
DATA_UNDER_ROOTS = ("/opt/homebrew/var", "/usr/local/var", "/opt/local/var")
# /dev/fd and /dev/std* are the command's own open files (bash's <(...) goes through them).
DEVICES = (
    "/dev/null",
    "/dev/zero",
    "/dev/random",
    "/dev/urandom",
    "/dev/stdin",
    "/dev/stdout",
    "/dev/stderr",
)

_BASE = """(version 1)
(deny default)
(allow process-exec process-fork)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))
(allow sysctl-read)
(allow file-read-metadata)
(allow file-read* (literal "/"))
(allow file-read* file-write-data {devices} (subpath "/dev/fd"))"""

# .env and .env.* anywhere readable, as is_hidden_name has it; a folder of that name (a
# virtualenv called .env) stays. Example and template files come back after, in the workspace.
_SECRETS = """(deny file-read* file-write*
  (require-all (regex #"/\\.env(\\.[^/]+)?$") (require-not (vnode-type DIRECTORY))))
(allow {rights}
  (require-all (subpath (param "WS")) (regex #"/\\.env\\.([^/]+\\.)?(example|sample|template)$")))"""

MODES = ("read-only", "workspace-write")


def build(
    mode: str,
    *,
    workspace: str,
    tmp: str = "",
    reads: tuple[str, ...] = (),
    protect: tuple[str, ...] = (),
) -> tuple[str, list[str]]:
    """The profile text and its -D definitions.

    reads: readable paths besides the workspace. protect: paths that stay read-only in
    workspace-write, such as .git or the code sophon runs from. tmp: the command's scratch folder.
    """
    if mode not in MODES:
        raise ValueError(f"no Seatbelt profile for mode {mode!r}")
    devices = " ".join(f'(literal "{device}")' for device in DEVICES)
    lines = [_BASE.format(devices=devices)]
    defines: list[str] = []

    def rule(text: str, name: str, path: str) -> None:
        if "\n" in path or "\0" in path:
            raise ValueError(f"path with a line break or NUL: {path!r}")
        lines.append(text.format(param=f'(param "{name}")'))
        defines.append(f"{name}={path}")

    for index, path in enumerate(reads):
        rule("(allow file-read* (subpath {param}))", f"R{index}", path)
    lines += [f'(deny file-read* (subpath "{folder}"))' for folder in DATA_UNDER_ROOTS]
    rule("(allow file-read* (subpath {param}))", "WS", workspace)
    writable = mode == "workspace-write"
    if writable:
        lines.append('(allow file-write* (subpath (param "WS")))')
    if tmp:
        rule("(allow file-read* file-write* (subpath {param}))", "TMP", tmp)
    rights = "file-read* file-write*" if writable else "file-read*"
    lines.append(_SECRETS.format(rights=rights))
    if writable:
        for index, path in enumerate(protect):  # last: nothing above may give them back
            rule("(deny file-write* (subpath {param}))", f"P{index}", path)
        # A folder on the way down to a protected path cannot be moved or removed: renamed away,
        # the path under its old name would be a new, writable one, and renamed back, the host
        # would load what was written there.
        for index, path in enumerate(_on_the_way(workspace, protect)):
            rule("(deny file-write-unlink (literal {param}))", f"A{index}", path)
    return "\n".join(lines), defines


def _on_the_way(workspace: str, protect: tuple[str, ...]) -> list[str]:
    """The folders strictly between the workspace and each protected path inside it."""
    root = workspace.rstrip("/")
    folders: list[str] = []
    for path in protect:
        if not path.startswith(root + "/"):
            continue
        parts = path[len(root) + 1 :].strip("/").split("/")
        for end in range(1, len(parts)):
            folder = "/".join([root, *parts[:end]])
            if folder not in folders:
                folders.append(folder)
    return folders


def argv(profile: str, defines: list[str], command: list[str]) -> list[str]:
    """sandbox-exec running command under the profile."""
    out = [SANDBOX_EXEC, "-p", profile]
    for define in defines:
        out += ["-D", define]
    return [*out, "--", *command]
