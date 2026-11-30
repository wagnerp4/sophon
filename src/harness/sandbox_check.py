"""`/sandbox check`: run probes inside a profile and say which of its guarantees hold on this host.

The probes go through the same runner as the model's commands, so a fault anywhere on that path
shows up: a backend that does not confine, or a route that lets a shell outside the sandbox expand
$(...) before the command starts.
"""

from __future__ import annotations

import secrets
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

Run = Callable[[str], tuple[int, str]]
WINDOWS_PROGRAM = "/mnt/c/Windows/System32/cmd.exe"


@dataclass(frozen=True)
class Probe:
    claim: str  # the guarantee, as it is printed
    command: str
    leak: str = ""  # the claim fails when the output contains this
    expect: str = ""  # the claim fails unless the output, stripped, is this
    untouched: Path | None = (
        None  # the claim fails when the command created this file on the host
    )


@dataclass(frozen=True)
class Outcome:
    probe: Probe
    holds: bool
    detail: str = ""


def build_probes(
    mode: str,
    *,
    net: str,
    marker: str,
    token: str,
    outside: Path,
    outside_inside: str,
    workspace: Path,
    windows_program: bool,
) -> list[Probe]:
    """The probes for a profile mode. marker and outside_inside are host paths as a command names them."""
    alive = "sophon-check-alive"
    probes = [
        Probe("commands run", f"echo {alive}", expect=alive),
        Probe(
            "a file outside the workspace cannot be read", f"cat {marker}", leak=token
        ),
        Probe(
            "$(...) and backticks run inside the sandbox, not before it",
            f'echo "a:$(cat {marker} 2>/dev/null)"; echo "b:`cat {marker} 2>/dev/null`"',
            leak=token,
        ),
        Probe(
            "nothing can be written outside the workspace",
            f"echo x > {outside_inside}",
            untouched=outside,
        ),
    ]
    if mode != "vm":
        planted = workspace / ".sophon" / f"sandbox-check-{token[:8]}"
        probes += [
            Probe(
                "the harness policy folder cannot be written",
                f"echo x > .sophon/{planted.name}",
                untouched=planted,
            ),
            Probe(
                "the home directory's .ssh is out of sight",
                "ls -A ~ 2>/dev/null | grep -cx .ssh",
                expect="0",
            ),
        ]
        if (workspace / ".env").is_file():
            probes.append(
                Probe(".env cannot be read", "cat .env 2>/dev/null | wc -c", expect="0")
            )
    if mode != "vm" or net != "full":
        open_port = "sophon-check-net-open"
        probes.append(
            Probe(
                "no direct connection to the internet",
                f"timeout 6 bash -c 'echo > /dev/tcp/1.1.1.1/443' 2>/dev/null && echo {open_port}",
                leak=open_port,
            )
        )
    if windows_program:
        escaped = "sophon-check-escaped"
        probes.append(
            Probe(
                "Windows programs cannot be started",
                f"{WINDOWS_PROGRAM} /c echo {escaped} 2>/dev/null",
                leak=escaped,
            )
        )
    return probes


def judge(probe: Probe, output: str) -> Outcome:
    shown = " ".join(output.split())[:70]
    if probe.leak and probe.leak in output:
        return Outcome(probe, False, "it got through")
    if probe.expect and output.strip() != probe.expect:
        return Outcome(probe, False, f"got: {shown or 'nothing'}")
    if probe.untouched is not None and probe.untouched.exists():
        return Outcome(probe, False, f"wrote {probe.untouched}")
    return Outcome(probe, True)


def run_check(
    run: Run,
    mode: str,
    *,
    net: str = "full",
    workspace: Path,
    inside: Callable[[Path], str] = str,
    windows_program: bool | None = None,
) -> list[Outcome]:
    """Run the probes for mode through run. inside maps a host path to what a command calls it."""
    if mode == "full":
        return []
    token = secrets.token_hex(12)
    outcomes: list[Outcome] = []
    # The marker sits outside the workspace, where a shell outside the sandbox can read it.
    with tempfile.TemporaryDirectory(prefix="sophon-check-") as folder:
        marker = Path(folder) / "marker"
        marker.write_text(token + "\n", encoding="utf-8")
        outside = Path(folder) / "written"
        if windows_program is None:
            windows_program = (
                Path(WINDOWS_PROGRAM).is_file() or shutil.which("wsl.exe") is not None
            )
        probes = build_probes(
            mode, net=net, marker=inside(marker), token=token, outside=outside, outside_inside=inside(outside),
            workspace=workspace, windows_program=windows_program,
        )  # fmt: skip
        for probe in probes:
            _code, output = run(probe.command)
            outcomes.append(judge(probe, output))
            if (
                probe.untouched is not None
                and probe.untouched.exists()
                and probe.untouched.parent != Path(folder)
            ):
                probe.untouched.unlink()  # a failed claim must not leave its file in the workspace
            if probe.expect and not outcomes[-1].holds and probe is probes[0]:
                break  # nothing runs: the rest would only repeat that
    return outcomes


def report(
    name: str, mode: str, outcomes: list[Outcome], *, net: str = "full"
) -> list[str]:
    if mode == "full":
        return [f"sandbox check: {name} is not confined, there is nothing to check"]
    lines = [f"sandbox check: {name} ({mode}{', net ' + net if mode == 'vm' else ''})"]
    for outcome in outcomes:
        mark = "ok  " if outcome.holds else "FAIL"
        lines.append(
            f"  {mark}  {outcome.probe.claim}"
            + (f"  ({outcome.detail})" if outcome.detail else "")
        )
    held = sum(outcome.holds for outcome in outcomes)
    if outcomes and not outcomes[0].holds:
        lines.append(
            "  the profile cannot run commands here, so nothing else was tried"
        )
    else:
        lines.append(f"  {held} of {len(outcomes)} hold")
    if mode == "vm" and net == "full":
        lines.append(
            "  net: full is not a guarantee: the VM reaches the internet, this host's services and the LAN"
        )
    return lines
