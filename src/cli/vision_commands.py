"""`/vision` and `/image`: whether the model is sent images, and which go with the next message."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _emit(msg: str) -> None:
    from cli.chat import _emit as emit  # looked up at call time so tests can patch it

    emit(msg)


def handle_vision(state: Any, arg: str) -> bool:
    from cli.agent_runtime import vision_on

    choice = arg.strip().lower()
    if choice in ("on", "off", "auto"):
        state.vision = "" if choice == "auto" else choice
    elif choice:
        _emit("usage: /vision [on|off|auto]")
        return False
    setting = (
        state.vision or os.environ.get("SOPHON_VISION", "").strip().lower() or "auto"
    )
    sent = vision_on(state)
    verdict = "sent to" if sent else "not sent to"
    _emit(f"vision: {setting}. Images are {verdict} {state.backend_id}.")
    if setting == "on" and not sent:
        _emit("(this local model's chat template takes no images)")
    if setting == "auto" and not sent and state.backend_id in ("lmstudio", "ollama"):
        _emit(
            "(a local server does not say whether its model takes images:"
            " /vision on if it does)"
        )
    return False


def handle_image(state: Any, arg: str) -> bool:
    from processing.vision.images import attachments

    text = arg.strip()
    if text == "clear":
        state.pending_images.clear()
    elif text == "vm":  # a fresh screenshot of the active profile's VM
        from harness import ensure_harness
        from integrations.shell.vm import result_images, vm_desktop, vm_name

        name = vm_name(ensure_harness(state).sandbox_profile)
        _code, output = vm_desktop("screenshot", name=name)
        _emit(output)
        state.pending_images.extend(result_images(output))
    elif text:
        paths, errors = attachments(text, state.project_root)
        for problem in errors:
            _emit(f"error: {problem}")
        state.pending_images.extend(paths)
    names = ", ".join(Path(path).name for path in state.pending_images) or "none"
    _emit(f"images for your next message: {names}")
    return False


def user_message(state: Any, line: str) -> dict[str, object]:
    """The user's turn, with the images /image collected for it."""
    from cli.chat import prepare_user_message_text

    message: dict[str, object] = {
        "role": "user",
        "content": prepare_user_message_text(state, line),
    }
    if state.pending_images:
        message["images"] = list(state.pending_images)
        state.pending_images.clear()
    return message
