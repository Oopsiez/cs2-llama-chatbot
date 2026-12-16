"""How long a real reply took, stage by stage, from the moment the bot heard the line.

The speed test times each part on its own; this times the replies the bot actually makes, in the
order they happen, so a slow queue, a long reply delay or a stalled model shows up as the stage it
is rather than as "the bot is slow".
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from .models import ChatMessage

# Marks a line the panel pushed through the bot to time it.
PROBE_MARK = "[speed test] "


@dataclass
class ReplyTiming:
    sender: str
    heard: str
    source: str
    heard_at: float
    probe: bool = False
    stages: dict[str, float] = field(default_factory=dict)
    reply: str = ""
    outcome: str = ""
    attempted: bool = False
    typed_at: float = 0.0
    typed_text: str = ""
    seen_after: float | None = None
    finished_at: float = 0.0
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _lap_at: float = field(default_factory=time.perf_counter, repr=False)

    @classmethod
    def begin(cls, message: ChatMessage, heard_at: float, queued_at: float) -> ReplyTiming:
        timing = cls(
            sender=message.sender,
            heard=message.text,
            source=message.source.value,
            heard_at=heard_at or message.timestamp,
            probe=message.raw.startswith(PROBE_MARK),
        )
        now = time.time()
        if message.is_voice and queued_at > timing.heard_at:
            timing.stages["transcribe"] = queued_at - timing.heard_at
        timing.stages["queue"] = max(0.0, now - max(queued_at, timing.heard_at))
        return timing

    def lap(self, stage: str) -> None:
        """Close `stage` at now; the next stage starts here."""
        now = time.perf_counter()
        self.stages[stage] = self.stages.get(stage, 0.0) + now - self._lap_at
        self._lap_at = now

    def restart_lap(self) -> None:
        self._lap_at = time.perf_counter()

    def mark_typed(self, text: str) -> None:
        self.typed_at = time.time()
        self.typed_text = text

    def mark_seen(self) -> bool:
        if self.seen_after is not None or not self.typed_at:
            return False
        self.seen_after = time.time() - self.heard_at
        return True

    def finish(self, reply: str, outcome: str) -> None:
        self.reply = reply
        self.outcome = outcome
        self.finished_at = time.time()
        self.done.set()

    @property
    def total(self) -> float:
        return max(0.0, (self.finished_at or time.time()) - self.heard_at)

    @property
    def slowest(self) -> str:
        return max(self.stages, key=lambda stage: self.stages[stage]) if self.stages else ""

    def report(self) -> str:
        clock = time.strftime("%H:%M:%S", time.localtime(self.heard_at))
        tag = "test" if self.probe else self.source
        head = f'{clock} [{tag}] {self.sender}: "{self.heard}"'
        head += f' -> "{self.reply}"' if self.reply else f" -> {self.outcome or 'no reply'}"
        parts = [f"{stage} {seconds:.1f} s" for stage, seconds in self.stages.items()]
        parts.append(f"total {self.total:.1f} s")
        if self.seen_after is not None:
            parts.append(f"in chat {self.seen_after:.1f} s after it was heard")
        elif self.typed_at:
            parts.append("not seen in console.log yet")
        slowest = f"  slowest: {self.slowest}" if self.slowest else ""
        return f"{head}\n  {' | '.join(parts)}{slowest}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sender": self.sender,
            "heard": self.heard,
            "source": self.source,
            "probe": self.probe,
            "heard_at": self.heard_at,
            "stages": {stage: round(seconds, 2) for stage, seconds in self.stages.items()},
            "reply": self.reply,
            "outcome": self.outcome,
            "total": round(self.total, 2),
            "seen_after": None if self.seen_after is None else round(self.seen_after, 2),
            "slowest": self.slowest,
            "report": self.report(),
        }


def summary(timings: list[ReplyTiming]) -> str:
    """One line over the recent replies: how long they took and which stage costs the most."""
    answered = [t for t in timings if t.reply]
    if not answered:
        return "no replies timed yet"
    totals = sorted(t.total for t in answered)
    median = totals[len(totals) // 2]
    worst: dict[str, float] = {}
    for timing in answered:
        for stage, seconds in timing.stages.items():
            worst[stage] = worst.get(stage, 0.0) + seconds
    stage = max(worst, key=lambda name: worst[name])
    failed = len(timings) - len(answered)
    tail = f", {failed} got no reply" if failed else ""
    return (
        f"{len(answered)} replies: typical {median:.1f} s, slowest {totals[-1]:.1f} s from hearing to done; "
        f"most of the time goes to {stage} ({worst[stage] / len(answered):.1f} s on average){tail}"
    )
