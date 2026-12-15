"""WebSocket topic enum + per-topic frame schemas.

The 14 production topics (per plan §7) plus PING/PONG heartbeat.
"""
from enum import StrEnum


class Topic(StrEnum):
    SCANNER = "SCANNER"
    POSITIONS = "POSITIONS"
    EQUITY = "EQUITY"
    REGIME = "REGIME"
    TRADES = "TRADES"
    LOGS = "LOGS"
    OPTIMIZER = "OPTIMIZER"
    EVOLUTION = "EVOLUTION"
    HEATMAP = "HEATMAP"
    HEALTH = "HEALTH"
    NEWS = "NEWS"
    OVERRIDES = "OVERRIDES"
    KPI = "KPI"
    SIMULATOR = "SIMULATOR"
    BREAKER = "BREAKER"          # P.41.E E1 — daily loss breaker tier changes
    HEARTBEAT = "HEARTBEAT"      # P.41.E E3 — periodic-task liveness
    PING = "PING"
    PONG = "PONG"


ALL_TOPICS = [t for t in Topic if t not in (Topic.PING, Topic.PONG)]
