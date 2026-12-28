"""Stable local policy identifiers shared by controllers and experiment reports."""

from typing import Literal

PolicyName = Literal[
    "balanced", "eco", "swift", "idm", "defensive", "smooth", "preview", "queue", "merge_assist"
]
PolicyResponse = Literal[
    "idm_follow",
    "stopping_distance",
    "jerk_limit",
    "anticipate",
    "queue_follow",
    "queue_start",
    "make_space",
]
DecisionReason = Literal[
    "accelerate", "cruise", "speed_limit", "follow", "brake", "stop", "yield_engine", PolicyResponse
]
