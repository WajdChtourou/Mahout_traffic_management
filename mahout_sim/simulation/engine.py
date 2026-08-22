"""Generic discrete-event simulation engine.

Simulation time is logical time.  No wall-clock sleeps, sockets, packet
threads, or network transport connections are involved.
"""

from __future__ import annotations

import heapq
from typing import Callable, List, Optional

from simulation.events import Event, EventType


class SimulationEngine:
    def __init__(self):
        self.now: float = 0.0
        self.events: List[Event] = []
        self._running = False
        self._sequence = 0

    def schedule_at(
        self,
        timestamp: float,
        event_type: EventType,
        handler: Callable,
        *args,
    ) -> Event:
        if timestamp < self.now:
            raise ValueError("cannot schedule an event in the past")
        self._sequence += 1
        event = Event(
            timestamp=timestamp,
            sequence=self._sequence,
            event_type=event_type,
            handler=handler,
            args=args,
        )
        heapq.heappush(self.events, event)
        return event

    def schedule(
        self,
        delay: float,
        event_type: EventType,
        handler: Callable,
        *args,
    ) -> Event:
        if delay < 0:
            raise ValueError("event delay cannot be negative")
        return self.schedule_at(self.now + delay, event_type, handler, *args)

    def run(self, until: Optional[float] = None) -> None:
        self._running = True
        while self.events and self._running:
            if until is not None and self.events[0].timestamp > until:
                self.now = until
                break

            event = heapq.heappop(self.events)
            self.now = event.timestamp
            event.handler(*event.args)

        if until is not None and self.now < until:
            self.now = until

    def stop(self) -> None:
        self._running = False

    @property
    def pending_events(self) -> int:
        return len(self.events)
