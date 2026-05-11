from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class MatchRow:
    match_id: int
    start_time: datetime | None = None
    duration_sec: int | None = None
    radiant_win: bool | None = None
    patch_id: int | None = None
    region_id: int | None = None
    mode_id: int | None = None
    lobby_type_id: int | None = None
    radiant_team_id: int | None = None
    dire_team_id: int | None = None
    dem_build: str | None = None
    parser_version: str | None = None


@dataclass
class MatchPlayerRow:
    slot: int
    player_id: int | None        # 64-bit Steam ID (None for bots / anonymous)
    team_side: str               # 'RADIANT' | 'DIRE'
    hero_id: int | None
    hero_npc_name: str | None = None   # e.g. 'npc_dota_hero_axe'  – used for slot resolution
    kills: int = 0
    deaths: int = 0
    assists: int = 0


@dataclass
class EventKillRow:
    time_ms: int
    seq: int
    killer_slot: int | None
    victim_slot: int | None


@dataclass
class EventDamageRow:
    time_ms: int
    seq: int
    actor_slot: int | None
    target_slot: int | None
    amount: int
    damage_type: str | None = None
    source_ability_id: int | None = None
    source_item_id: int | None = None


@dataclass
class ParsedMatchBundle:
    match: MatchRow
    players: list[MatchPlayerRow] = field(default_factory=list)
    kills: list[EventKillRow] = field(default_factory=list)
    damages: list[EventDamageRow] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
