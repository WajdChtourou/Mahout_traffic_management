from enum import Enum, auto
from dataclasses import dataclass, field
from typing import Callable, Any, Tuple


class EventType(Enum):
    FLOW_START = auto()
    FLOW_END = auto()


@dataclass(order=True)
class Event:
    # timestamp and sequence are the only ordering fields.  The latter
    # makes simultaneous events deterministic without comparing handlers.
    timestamp: float
    sequence: int
    event_type: EventType = field(compare=False)
    handler: Callable = field(compare=False)
    args: Tuple[Any, ...] = field(compare=False, default_factory=tuple)
