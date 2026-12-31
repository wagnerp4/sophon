"""A scripted chat engine for the serve tests: what a message asks for decides what the turn publishes."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from cli.serve.bus import EventBus
from cli.serve.skill_tasks import NoSkill


class ScriptedEngine:
    """Stands in for the chat engine. What a message asks for decides what the turn publishes."""

    def __init__(self, bus: EventBus, approvals) -> None:
        self.bus = bus
        self.approvals = approvals
        self.seq = 0
        self.remembered: list[dict] = []
        self.stop = threading.Event()
        self.decisions: list[tuple[str, str]] = []

    def _publish(self, event_type: str, **data: object) -> dict:
        self.seq += 1
        record = {"seq": self.seq, "type": event_type, "span_id": None, "data": data}
        self.bus.publish(record)
        return record

    def begin_turn(self) -> None:
        self.stop.clear()

    def run_turn(self, text: str) -> None:
        self.remembered.append({"role": "user", "content": text})
        self._publish("turn.start")
        if text == "ask":
            pending = self.approvals.open(
                SimpleNamespace(tool="shell_exec", persist_offered=True, summary="ls")
            )
            self._publish("approval.request", request_id=pending.request_id)
            decision, source = self.approvals.wait(pending)
            self.decisions.append((decision, source))
            self._publish("approval.decision", decision=decision, source=source)
            self._publish(
                "run.end", status="completed" if decision != "timeout" else "error"
            )
            return
        if text == "wait":
            self.stop.wait(5.0)
            self._publish(
                "run.end", status="cancelled" if self.stop.is_set() else "timeout"
            )
            return
        self._publish("model.response", text="hi")
        self._publish("run.end", status="completed")

    def skills(self) -> list[dict]:
        return []

    def skill_task(self, name: str, rest: str) -> str:
        raise NoSkill(f"no skill {name}")

    def pending_edit(self) -> None:
        return None

    def history(self) -> list[dict]:
        return self.remembered

    def restore(self, messages: list[dict]) -> None:
        self.remembered = list(messages)

    def interrupt(self) -> None:
        self.stop.set()

    def facts(self) -> dict:
        return {"model": "scripted", "sandbox_profile": "full", "network": True}

    def close(self) -> None:
        self.stop.set()
