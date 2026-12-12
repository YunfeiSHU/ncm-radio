"""Pydantic 数据模型：SQLite 行、API 请求/响应共用。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.utils import now_iso

TrackType = Literal["collected", "discovery"]
FeedbackAction = Literal["like", "unlike", "play", "skip", "dislike"]


class Song(BaseModel):
    """songs 表映射。"""

    song_id: str
    name: str
    artist_ids: list[str] = Field(default_factory=list)
    artist_names: list[str] = Field(default_factory=list)
    album_name: str = ""
    publish_year: int | None = None
    duration_ms: int = 0
    tags: list[str] = Field(default_factory=list)
    popularity: float = 0.0
    source: Literal["ncm_fav", "ncm_playlist", "ncm_candidate", "local_file"] = "ncm_candidate"
    recall_channel: str = ""
    local_path: str | None = None
    cover_url: str = ""
    updated_at: str = Field(default_factory=now_iso)

    @field_validator("cover_url", "recall_channel", mode="before")
    @classmethod
    def _coerce_cover_url(cls, value):  # noqa: ANN001
        return str(value or "").strip()

    @field_validator("artist_ids", "artist_names", "tags", mode="before")
    @classmethod
    def _coerce_list(cls, value):  # noqa: ANN001
        if value is None:
            return []
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return [str(v) for v in value]

    @field_validator("popularity", mode="before")
    @classmethod
    def _coerce_popularity(cls, value):  # noqa: ANN001
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0


class LibraryEntry(BaseModel):
    """user_library 表映射。"""

    song_id: str
    is_favorite: bool = False
    playlist_names: list[str] = Field(default_factory=list)
    play_count: int = 0
    added_at: str = Field(default_factory=now_iso)
    last_recommended_at: str | None = None

    @field_validator("playlist_names", mode="before")
    @classmethod
    def _coerce_playlists(cls, value):  # noqa: ANN001
        if value is None:
            return []
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return [str(v) for v in value]


class FeedbackRequest(BaseModel):
    song_id: str
    track_type: TrackType = "collected"
    action: FeedbackAction


class FeedbackResult(BaseModel):
    ok: bool = True
    song_id: str
    action: FeedbackAction
    message: str = ""
    ncm_synced: bool = False
    ncm_message: str = ""


class PlayLinks(BaseModel):
    orpheus: str
    web: str
    local_path: str | None = None


class ScoreBreakdown(BaseModel):
    artist: float = 0.0
    tag: float = 0.0
    decade: float = 0.0
    popularity: float = 0.0
    exploration: float = 0.0
    memory: float = 0.0


class RecommendedSong(BaseModel):
    song_id: str
    name: str
    artist_ids: list[str] = Field(default_factory=list)
    artist_names: list[str] = Field(default_factory=list)
    album_name: str = ""
    publish_year: int | None = None
    duration_ms: int = 0
    tags: list[str] = Field(default_factory=list)
    popularity: float = 0.0
    source: str = "ncm_candidate"
    recall_channel: str = ""
    local_path: str | None = None
    cover_url: str = ""
    is_favorite: bool = False
    track_type: TrackType
    score: float = 0.0
    reason: str = ""
    playlist_names: list[str] = Field(default_factory=list)
    play_count: int = 0
    added_at: str | None = None
    play_links: PlayLinks
    score_breakdown: ScoreBreakdown = Field(default_factory=ScoreBreakdown)


class ArtistWeight(BaseModel):
    name: str
    artist_id: str = ""
    weight: float


class TagWeight(BaseModel):
    tag: str
    weight: float


class PopularityPreference(BaseModel):
    mean: float = 50.0
    std: float = 20.0
    niche_index: float = 0.5
    label: str = "均衡"


class SeedSongBrief(BaseModel):
    song_id: str
    name: str
    artist_names: list[str] = Field(default_factory=list)
    score: float = 0.0


class ProfileOverrides(BaseModel):
    pin_tags: list[str] = Field(default_factory=list)
    ban_tags: list[str] = Field(default_factory=list)
    pin_artists: list[str] = Field(default_factory=list)
    ban_artists: list[str] = Field(default_factory=list)


class ProfileOverrideRequest(BaseModel):
    kind: Literal["tag", "artist"]
    value: str = Field(..., min_length=1, max_length=80)
    action: Literal["pin", "ban", "clear"]


class ProfileSummary(BaseModel):
    top_artists: list[ArtistWeight] = Field(default_factory=list)
    top_tags: list[TagWeight] = Field(default_factory=list)
    decade_weights: dict[str, float] = Field(default_factory=dict)
    popularity_pref: PopularityPreference = Field(default_factory=PopularityPreference)
    top_seed_songs: list[SeedSongBrief] = Field(default_factory=list)
    total_collected: int = 0
    total_playlists: int = 0
    total_plays: int = 0
    summary_text: str = ""
    overrides: ProfileOverrides = Field(default_factory=ProfileOverrides)
    updated_at: str | None = None


class SyncRequest(BaseModel):
    fetch_candidates: bool = True
    candidate_limit: int = 240
    local_dir: str | None = None


class CookieLoginRequest(BaseModel):
    cookie: str


class UidBindRequest(BaseModel):
    uid_or_link: str


class SyncResult(BaseModel):
    ok: bool
    mode: str
    message: str = ""
    favorite_count: int = 0
    playlist_song_count: int = 0
    candidate_count: int = 0
    profile_updated: bool = False
    errors: list[str] = Field(default_factory=list)


class StatusResponse(BaseModel):
    mode: str
    db_path: str
    library_count: int = 0
    favorite_count: int = 0
    playlist_song_count: int = 0
    candidate_count: int = 0
    feedback_count: int = 0
    last_sync_at: str | None = None
    ncm_logged_in: bool = False
    has_mock_data: bool = False
    local_music_dir: str = ""


class HealthResponse(BaseModel):
    ok: bool = True
    version: str = ""


class SettingsPayload(BaseModel):
    mode: Literal["ncm", "local_dir", "mock"] | None = None
    ncm_transport: Literal["direct", "http"] | None = None
    local_music_dir: str | None = None
    explore_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    max_per_artist: int | None = Field(default=None, ge=1, le=10)
    rediscover_min_age_days: int | None = Field(default=None, ge=1, le=3650)
    preset: Literal["comfort", "balanced", "dig", "retro", "custom"] | None = None
    artist_tag_balance: float | None = Field(default=None, ge=0.0, le=1.0)
    niche_bias: float | None = Field(default=None, ge=0.0, le=1.0)
    cloud_pool_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
