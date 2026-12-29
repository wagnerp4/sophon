"""`/vision` and `/image`: whether the model is sent images, and which go with the next message."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any


def handle_vision(state: Any, arg: str, emit: Callable[[str], None]) -> None:
    from cli.agent_runtime import vision_on
    from processing.vision.images import vision_setting

    choice = arg.strip().lower()
    if choice in ("on", "off", "auto"):
        state.vision = choice  # auto too: it overrides SOPHON_VISION for the session
    elif choice:
        emit("usage: /vision [on|off|auto]")
        return
    setting = vision_setting(state.vision or os.environ.get("SOPHON_VISION", ""))
    sent = vision_on(state)
    emit(
        f"vision: {setting}. Images are {'sent to' if sent else 'not sent to'} {state.backend_id}."
    )
    if setting == "on" and not sent:
        if getattr(getattr(state, "model", None), "engine", "") == "mlx":
            emit(
                "(the MLX engine takes no images yet: SOPHON_HF_ENGINE=torch for this model)"
            )
        else:
            emit("(this local model's chat template takes no images)")
    if setting == "auto" and not sent and state.backend_id in ("lmstudio", "ollama"):
        emit(
            "(the server does not say that this model takes images: /vision on if it does)"
        )


def handle_image(state: Any, arg: str, emit: Callable[[str], None]) -> None:
    from processing.vision.images import attachments

    text = arg.strip()
    if text == "clear":
        state.pending_images.clear()
    elif text:
        paths, errors = attachments(text, state.project_root)
        for problem in errors:
            emit(f"error: {problem}")
        state.pending_images.extend(p for p in paths if p not in state.pending_images)
    names = ", ".join(Path(path).name for path in state.pending_images) or "none"
    emit(f"images for your next message: {names}")


def drop_failed_turn(state: Any, emit: Callable[[str], None]) -> None:
    """Drop the user turn that got no answer. Its images wait for the next message again."""
    from processing.vision.images import message_images

    messages = getattr(state, "messages", None)
    if not messages or messages[-1].get("role") != "user":
        return
    images = message_images(messages.pop())
    state.turn_dropped = True
    pending = getattr(state, "pending_images", None)
    if images and pending is not None:
        pending[:0] = [path for path in images if path not in pending]
        names = ", ".join(Path(path).name for path in pending)
        emit(f"(images kept for your next message: {names})")


def user_message(state: Any, text: str) -> dict[str, object]:
    """The user's turn with its prepared text, and the images /image collected for it."""
    message: dict[str, object] = {"role": "user", "content": text}
    pending = getattr(state, "pending_images", None)
    if pending:
        message["images"] = list(pending)
        pending.clear()
    return message
