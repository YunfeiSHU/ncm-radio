"""HTTP API 路由。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
import requests

from app.adapters.audio_cache import AudioStreamCache, RangeNotSatisfiableError, parse_range_header
from app.adapters.base import is_real_song_id
from app.adapters.local_dir_adapter import AUDIO_SUFFIXES, LocalDirAdapter
from app.adapters.ncm_adapter import NCMAdapter, NCMError
from app.config import default_data_dir, is_mock_mode, project_path, save_user_config
from app.db import Database
from app.engine.profiler import UserProfiler, normalize_profile_overrides
from app.engine.recommender import MusicRecommender
from app.models import (
    CookieLoginRequest,
    FeedbackRequest,
    FeedbackResult,
    LibraryEntry,
    ProfileOverrideRequest,
    ProfileSummary,
    RecommendedSong,
    SettingsPayload,
    StatusResponse,
    SyncRequest,
    SyncResult,
    UidBindRequest,
)
from app.utils import now_iso

router = APIRouter(prefix="/api", tags=["api"])


# ---------------------------------------------------------------------- 依赖
def get_db(request: Request) -> Database:
    return request.app.state.db


def get_profiler(request: Request) -> UserProfiler:
    return request.app.state.profiler


def get_recommender(request: Request) -> MusicRecommender:
    return request.app.state.recommender


def get_config(request: Request) -> dict:
    return request.app.state.config


DbDep = Annotated[Database, Depends(get_db)]
ProfilerDep = Annotated[UserProfiler, Depends(get_profiler)]
RecommenderDep = Annotated[MusicRecommender, Depends(get_recommender)]
ConfigDep = Annotated[dict, Depends(get_config)]


def _ncm_adapter(request: Request) -> NCMAdapter:
    adapter = getattr(request.app.state, "ncm_adapter", None)
    if adapter is None:
        adapter = NCMAdapter(request.app.state.db, request.app.state.config)
        request.app.state.ncm_adapter = adapter
    return adapter


def get_ncm_adapter(request: Request) -> NCMAdapter:
    return _ncm_adapter(request)


def _audio_cache(request: Request) -> AudioStreamCache:
    cache = getattr(request.app.state, "audio_cache", None)
    if cache is None:
        cache = AudioStreamCache(default_data_dir() / "data" / "audio_cache")
        request.app.state.audio_cache = cache
    return cache


NcmDep = Annotated[NCMAdapter, Depends(get_ncm_adapter)]


def _resolve_local_dir(db: Database, config: dict, override: str | None = None) -> str:
    if override and override.strip():
        return override.strip()
    stored = db.load_profile("local_music_dir")
    if stored and str(stored).strip():
        return str(stored).strip()
    return str(config.get("data_source", {}).get("local_music_dir") or "").strip()


# ---------------------------------------------------------------------- 状态
@router.get("/status", response_model=StatusResponse)
def get_status(db: DbDep, config: ConfigDep) -> StatusResponse:
    stats = db.stats()
    mode = str(config["data_source"].get("mode", "mock"))

    session_file = config["data_source"].get("session_file") or "data/session.json"
    session_path = project_path(session_file)

    return StatusResponse(
        mode=mode,
        db_path=str(db.path),
        library_count=stats.get("library_count", 0),
        favorite_count=stats.get("favorite_count", 0),
        playlist_song_count=stats.get("playlist_song_count", 0),
        candidate_count=stats.get("candidate_count", 0),
        feedback_count=stats.get("feedback_count", 0),
        last_sync_at=db.get_sync_time(),
        ncm_logged_in=mode == "ncm" and session_path.exists(),
        has_mock_data=bool(db.load_profile("mock_seeded_at")),
        local_music_dir=_resolve_local_dir(db, config),
    )


# ---------------------------------------------------------------------- 登录 / 桌面端账号接入
@router.get("/ncm/status")
def ncm_login_status(adapter: NcmDep) -> dict:
    """查询网易云账号接入状态（Cookie 或桌面端 UID）。"""
    return adapter.login_status()


@router.post("/ncm/cookie")
def ncm_login_cookie(payload: CookieLoginRequest, adapter: NcmDep) -> dict:
    """通过 Cookie（MUSIC_U 或完整 Cookie）免扫码登录并持久化会话。"""
    return adapter.login_with_cookie(payload.cookie)


@router.post("/ncm/uid")
def ncm_bind_uid(payload: UidBindRequest, adapter: NcmDep) -> dict:
    """通过网易云桌面端个人主页链接或 UID 免扫码绑定账号。"""
    return adapter.bind_uid(payload.uid_or_link)


@router.get("/ncm/song-url/{song_id}")
def ncm_song_url(
    song_id: str,
    adapter: NcmDep,
    level: str = Query("exhigh", pattern="^(standard|higher|exhigh|lossless|hires)$"),
    force_refresh: bool = Query(False),
) -> dict:
    """获取网易云歌曲的音频播放直链信息。"""
    if not is_real_song_id(song_id):
        raise HTTPException(status_code=400, detail="非真实网易云歌曲 ID")
    return adapter.get_song_url(song_id, level=level, force_refresh=force_refresh)


@router.get("/ncm/stream/{song_id}")
def ncm_stream_audio(
    song_id: str,
    request: Request,
    adapter: NcmDep,
    level: str = Query("exhigh", pattern="^(standard|higher|exhigh|lossless|hires)$"),
) -> StreamingResponse:
    """代理网易云音频流（内置渐进磁盘缓存与自动断点续传，支持 Range 拖动）。"""
    if not is_real_song_id(song_id):
        raise HTTPException(status_code=400, detail="非真实网易云歌曲 ID")

    cache = _audio_cache(request)
    job = cache.ensure_job(
        song_id,
        level,
        lambda force_refresh=False: adapter.get_song_url(
            song_id, level=level, force_refresh=force_refresh
        ),
    )
    try:
        job.wait_ready(timeout=20.0)
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc

    if job.not_found_message:
        raise HTTPException(status_code=404, detail=job.not_found_message)
    if job.error and job.downloaded == 0:
        raise HTTPException(status_code=502, detail=job.error)

    try:
        byte_range = parse_range_header(request.headers.get("range"), job.total_size)
    except RangeNotSatisfiableError as exc:
        total_label = str(job.total_size) if job.total_size is not None else "*"
        raise HTTPException(
            status_code=416,
            detail=str(exc),
            headers={"Content-Range": f"bytes */{total_label}"},
        ) from exc

    response_headers: dict[str, str] = {"Accept-Ranges": "bytes"}
    if job.free_trial:
        response_headers["X-NCM-Free-Trial"] = "1"
        if job.free_trial_end is not None:
            response_headers["X-NCM-Free-Trial-End"] = str(job.free_trial_end)

    if byte_range is not None:
        start, end = byte_range
        status_code = 206
        if end is not None and job.total_size is not None:
            response_headers["Content-Range"] = f"bytes {start}-{end}/{job.total_size}"
            response_headers["Content-Length"] = str(end - start + 1)
        else:
            response_headers["Content-Range"] = f"bytes {start}-*/*"
    else:
        start = 0
        end = (job.total_size - 1) if job.total_size is not None else None
        status_code = 200
        if job.total_size is not None:
            response_headers["Content-Length"] = str(job.total_size)

    return StreamingResponse(
        cache.iter_file_range(job, start, end),
        status_code=status_code,
        media_type=job.media_type,
        headers=response_headers,
    )


@router.get("/ncm/cover/{song_id}")
def ncm_cover_image(song_id: str, request: Request, db: DbDep, config: ConfigDep):
    """获取并本地缓存网易云歌曲专辑封面（兼容旧曲库自动补全，避免前端防盗链拦截）。"""
    if not is_real_song_id(song_id):
        raise HTTPException(status_code=404, detail="非网易云歌曲")

    cover_dir = default_data_dir() / "data" / "covers"
    cached_file = cover_dir / f"{song_id}.jpg"
    if cached_file.is_file():
        return FileResponse(cached_file, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=604800"})

    song = db.get_song(song_id) or {}
    cover_url = str(song.get("cover_url") or "").strip()
    if not cover_url and str(config["data_source"].get("mode", "")).lower() == "ncm":
        cover_url = _ncm_adapter(request).ensure_covers([song_id]).get(song_id, "")
    if not cover_url:
        raise HTTPException(status_code=404, detail="暂无专辑封面")

    try:
        upstream = requests.get(
            cover_url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"},
            timeout=10,
        )
        upstream.raise_for_status()
        content = upstream.content
        media_type = upstream.headers.get("Content-Type") or "image/jpeg"
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"拉取封面失败：{exc}") from exc

    if content:
        try:
            cover_dir.mkdir(parents=True, exist_ok=True)
            cached_file.write_bytes(content)
        except OSError:
            pass
    return Response(content=content, media_type=media_type, headers={"Cache-Control": "public, max-age=604800"})


@router.post("/ncm/qr")
def ncm_qr(adapter: NcmDep) -> dict:
    """生成扫码登录二维码（返回 unikey / qrurl / qrimg）。"""
    try:
        key = adapter.qr_key()["unikey"]
        return adapter.qr_create(key)
    except NCMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/ncm/qr/check")
def ncm_qr_check(adapter: NcmDep, key: str = Query(..., min_length=1)) -> dict:
    """轮询扫码状态：801 等待 / 802 已扫待确认 / 803 成功 / 800 过期。"""
    try:
        return adapter.qr_check(key)
    except NCMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ---------------------------------------------------------------------- 同步
@router.post("/sync", response_model=SyncResult)
def sync_data(request: Request, db: DbDep, config: ConfigDep, profiler: ProfilerDep, payload: SyncRequest | None = None) -> SyncResult:
    payload = payload or SyncRequest()
    mode = str(config["data_source"].get("mode", "mock"))

    if mode == "local_dir":
        target_dir = _resolve_local_dir(db, config, payload.local_dir)
        if not target_dir or not Path(target_dir).is_dir():
            return SyncResult(
                ok=False,
                mode=mode,
                message=f"本地目录无效或不存在：{target_dir or '请先填入网易云桌面端下载目录'}",
            )

        if db.load_profile("mock_seeded_at"):
            db.clear()
        db.save_profile("local_music_dir", target_dir)
        config.setdefault("data_source", {})["local_music_dir"] = target_dir

        local_adapter = LocalDirAdapter(db, config)
        synced = local_adapter.sync_user_library(target_dir)
        profiler.build_profile()
        db.set_sync_time()

        count = int(synced.get("local_files", 0))
        skipped_ncm = int(synced.get("skipped_ncm", 0))
        errors = list(synced.get("errors") or [])
        if count > 0:
            message = f"桌面本地曲库扫描完成：导入 {count} 首音频"
            if skipped_ncm > 0:
                message += f"（跳过 {skipped_ncm} 个加密 .ncm 文件）"
        else:
            message = errors[0] if errors else "未扫描到有效音频文件"

        return SyncResult(
            ok=count > 0,
            mode=mode,
            message=message,
            favorite_count=db.count_favorites(),
            playlist_song_count=db.count_playlist_songs(),
            candidate_count=db.count_songs("ncm_candidate"),
            profile_updated=True,
            errors=errors,
        )

    if mode != "ncm":
        from app.mock_data import seed_mock_data

        seeded = 0
        if db.count_library() == 0:
            stats = seed_mock_data(db, reset=False)
            seeded = stats["favorites"]
        profiler.build_profile()
        db.set_sync_time()
        message = (
            f"模拟模式：已写入 {seeded} 首收藏与对应候选池"
            if seeded
            else "模拟模式：数据已存在，已重算个人画像"
        )
        return SyncResult(
            ok=True,
            mode=mode,
            message=message,
            favorite_count=db.count_favorites(),
            candidate_count=db.count_songs("ncm_candidate"),
            profile_updated=True,
        )

    adapter = _ncm_adapter(request)
    status = adapter.login_status()
    if not status.get("logged_in"):
        return SyncResult(ok=False, mode=mode, message=status.get("message", "未登录网易云"))

    # 首次真实同步：清掉模拟数据，避免假歌污染真实推荐
    if db.load_profile("mock_seeded_at"):
        db.clear()

    errors: list[str] = []
    synced: dict = {"favorites": 0, "playlists": 0}
    try:
        synced = adapter.sync_user_library()
        errors.extend(synced.get("errors") or [])
    except Exception as exc:  # 单次同步失败不应让服务崩溃
        errors.append(f"同步收藏失败：{exc}")

    profile = profiler.build_profile()
    recommender = request.app.state.recommender
    if payload.fetch_candidates:
        try:
            adapter.fetch_discovery_candidates(
                recommender.top_seed_songs(10),
                recommender.top_seed_artists(10),
                limit=payload.candidate_limit,
            )
        except NCMError as exc:
            errors.append(str(exc))
        except Exception as exc:  # pragma: no cover - 网络异常兜底
            errors.append(f"抓取候选失败：{exc}")

    return SyncResult(
        ok=not errors or bool(profile),
        mode=mode,
        message="同步完成" + (f"，{len(errors)} 个接口失败（已跳过）" if errors else ""),
        favorite_count=db.count_favorites(),
        playlist_song_count=db.count_playlist_songs(),
        candidate_count=db.count_songs("ncm_candidate"),
        profile_updated=True,
        errors=errors,
    )


# ---------------------------------------------------------------------- 画像
@router.get("/profile", response_model=ProfileSummary)
def get_profile(db: DbDep, profiler: ProfilerDep) -> ProfileSummary:
    summary = profiler.get_profile_summary()
    return ProfileSummary(**summary)


@router.post("/profile/override", response_model=ProfileSummary)
def override_profile(
    payload: ProfileOverrideRequest,
    db: DbDep,
    profiler: ProfilerDep,
) -> ProfileSummary:
    value = payload.value.strip()
    overrides = normalize_profile_overrides(db.load_profile("profile_overrides", {}))
    pin_key = "pin_tags" if payload.kind == "tag" else "pin_artists"
    ban_key = "ban_tags" if payload.kind == "tag" else "ban_artists"

    overrides[pin_key] = [v for v in overrides[pin_key] if v != value]
    overrides[ban_key] = [v for v in overrides[ban_key] if v != value]
    if payload.action == "pin":
        overrides[pin_key].append(value)
    elif payload.action == "ban":
        overrides[ban_key].append(value)

    db.save_profile("profile_overrides", overrides)
    profiler.build_profile()
    return ProfileSummary(**profiler.get_profile_summary())


# ---------------------------------------------------------------------- 推荐
def _fill_missing_covers(request: Request, songs: list[RecommendedSong], config: dict) -> list[RecommendedSong]:
    if str((config.get("data_source") or {}).get("mode", "")).lower() != "ncm":
        return songs
    missing_ids = [s.song_id for s in songs if not s.cover_url and is_real_song_id(s.song_id)]
    if missing_ids:
        try:
            covers = _ncm_adapter(request).ensure_covers(missing_ids)
            for song in songs:
                if not song.cover_url and song.song_id in covers:
                    song.cover_url = covers[song.song_id]
        except Exception:
            pass
    return songs


def _recommend_playable_queue(
    request: Request,
    recommender: MusicRecommender,
    config: dict,
    track_type: str,
    limit: int,
    fetch_fn: Callable[[int, bool, set[str]], list[RecommendedSong]],
) -> list[RecommendedSong]:
    """在 NCM 模式下批量过滤掉仅试听片段或无直链歌曲，再记录最终展示的推荐历史。"""
    mode = str((config.get("data_source") or {}).get("mode", "")).lower()
    if mode != "ncm":
        return fetch_fn(limit, True, set())

    adapter = _ncm_adapter(request)
    oversample = min(60, max(limit * 3, limit + 15))
    playable: list[RecommendedSong] = []
    seen_ids: set[str] = set()

    for _ in range(3):
        candidates = fetch_fn(oversample, False, seen_ids)
        if not candidates:
            break
        seen_ids.update(song.song_id for song in candidates)
        kept = adapter.filter_playable_songs(candidates, limit=limit - len(playable))
        playable.extend(kept)
        if len(playable) >= limit or len(candidates) < oversample:
            break

    final_songs = playable[:limit]
    if final_songs:
        if track_type == "collected":
            recommender.db.update_last_recommended([item.song_id for item in final_songs])
        else:
            recommender._remember_discovery(final_songs)

    return _fill_missing_covers(request, final_songs, config)


@router.get("/recommend/collected", response_model=list[RecommendedSong])
def recommend_collected(
    request: Request,
    recommender: RecommenderDep,
    config: ConfigDep,
    limit: int = Query(10, ge=1, le=50),
    mode: str = Query("heard", pattern="^(heard|rediscover|comfort)$"),
) -> list[RecommendedSong]:
    return _recommend_playable_queue(
        request,
        recommender,
        config,
        "collected",
        limit,
        lambda lim, remember, exc: recommender.recommend_collected(
            limit=lim,
            mode=mode,
            remember=remember,
            exclude_ids=exc,
        ),
    )


@router.get("/recommend/discovery", response_model=list[RecommendedSong])
def recommend_discovery(
    request: Request,
    recommender: RecommenderDep,
    config: ConfigDep,
    limit: int = Query(10, ge=1, le=50),
    explore_rate: float = Query(0.2, ge=0.0, le=1.0),
) -> list[RecommendedSong]:
    return _recommend_playable_queue(
        request,
        recommender,
        config,
        "discovery",
        limit,
        lambda lim, remember, exc: recommender.recommend_discovery(
            limit=lim,
            explore_rate=explore_rate,
            remember=remember,
            exclude_ids=exc,
        ),
    )


# ---------------------------------------------------------------------- 反馈
@router.post("/feedback", response_model=FeedbackResult)
def submit_feedback(
    payload: FeedbackRequest,
    request: Request,
    db: DbDep,
    profiler: ProfilerDep,
    config: ConfigDep,
) -> FeedbackResult:
    song = db.get_song(payload.song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"歌曲不存在: {payload.song_id}")

    db.add_feedback(payload.song_id, payload.track_type, payload.action)

    message = ""
    if payload.action == "like":
        existing = db.get_library_entry(payload.song_id)
        db.upsert_library_entries(
            [
                LibraryEntry(
                    song_id=payload.song_id,
                    is_favorite=True,
                    playlist_names=(existing or {}).get("playlist_names", []),
                    play_count=(existing or {}).get("play_count", 0),
                    added_at=(existing or {}).get("added_at") or now_iso(),
                )
            ]
        )
        message = "已加入喜欢"
    elif payload.action == "unlike":
        db.set_favorite(payload.song_id, False)
        message = "已取消喜欢"
    elif payload.action == "play":
        db.increment_play_count(payload.song_id)
        message = "已记录播放"
    elif payload.action == "dislike":
        message = "已拉黑，后续不再推荐"
    elif payload.action == "skip":
        message = "已跳过"

    if payload.action in {"like", "unlike", "dislike"}:
        try:
            profiler.build_profile()
        except Exception:  # pragma: no cover - 画像失败不影响反馈落库
            pass

    ncm_synced = False
    ncm_message = ""
    mode = str((config.get("data_source") or {}).get("mode", "")).lower()
    if payload.action in {"like", "unlike", "dislike"} and mode == "ncm":
        ncm_synced, ncm_message = _ncm_adapter(request).sync_feedback(payload.song_id, payload.action)
        if ncm_synced:
            message = ncm_message
        elif ncm_message:
            message = f"{message}（{ncm_message}）"

    return FeedbackResult(
        ok=True,
        song_id=payload.song_id,
        action=payload.action,
        message=message,
        ncm_synced=ncm_synced,
        ncm_message=ncm_message,
    )


def _validated_local_audio_path(song_id: str, db: Database, config: dict) -> Path:
    song = db.get_song(song_id)
    if not song or not song.get("local_path"):
        raise HTTPException(status_code=404, detail="本地音频不存在")

    root_dir = _resolve_local_dir(db, config)
    if not root_dir:
        raise HTTPException(status_code=403, detail="未配置本地音乐目录")

    root_resolved = Path(root_dir).resolve()
    file_path = Path(song["local_path"]).resolve()
    if not file_path.is_relative_to(root_resolved):
        raise HTTPException(status_code=403, detail="文件路径不在已配置的本地目录内")
    if not file_path.is_file() or file_path.suffix.lower() not in AUDIO_SUFFIXES:
        raise HTTPException(status_code=404, detail="音频文件不存在或格式不支持")
    return file_path


# ---------------------------------------------------------------------- 本地音频
@router.get("/local/audio/{song_id}")
def stream_local_audio(song_id: str, db: DbDep, config: ConfigDep) -> FileResponse:
    file_path = _validated_local_audio_path(song_id, db, config)
    return FileResponse(file_path, filename=file_path.name)


# ---------------------------------------------------------------------- 工具
@router.get("/settings")
def get_settings(config: ConfigDep) -> dict:
    ds = config.get("data_source") or {}
    rec = config.get("recommend") or {}
    raw_niche = rec.get("niche_bias")
    return {
        "mode": str(ds.get("mode", "mock")),
        "ncm_transport": str(ds.get("ncm_transport", "direct")),
        "local_music_dir": str(ds.get("local_music_dir") or ""),
        "explore_rate": float(rec.get("explore_rate", 0.2)),
        "max_per_artist": int(rec.get("max_per_artist", 2)),
        "rediscover_min_age_days": int(rec.get("rediscover_min_age_days", 60)),
        "preset": str(rec.get("preset") or "balanced"),
        "artist_tag_balance": float(rec.get("artist_tag_balance", 0.5)),
        "niche_bias": float(raw_niche) if raw_niche is not None else None,
        "cloud_pool_ratio": float(rec.get("cloud_pool_ratio", 0.4)),
    }


@router.post("/settings")
def update_settings(payload: SettingsPayload, request: Request, config: ConfigDep) -> dict:
    ds_patch: dict = {}
    rec_patch: dict = {}
    if payload.mode is not None:
        ds_patch["mode"] = payload.mode
    if payload.ncm_transport is not None:
        ds_patch["ncm_transport"] = payload.ncm_transport
    if payload.local_music_dir is not None:
        ds_patch["local_music_dir"] = payload.local_music_dir.strip()
    if payload.explore_rate is not None:
        rec_patch["explore_rate"] = float(payload.explore_rate)
    if payload.max_per_artist is not None:
        rec_patch["max_per_artist"] = int(payload.max_per_artist)
    if payload.rediscover_min_age_days is not None:
        rec_patch["rediscover_min_age_days"] = int(payload.rediscover_min_age_days)
    if payload.preset is not None:
        rec_patch["preset"] = payload.preset
    if payload.artist_tag_balance is not None:
        rec_patch["artist_tag_balance"] = float(payload.artist_tag_balance)
    if payload.niche_bias is not None:
        rec_patch["niche_bias"] = float(payload.niche_bias)
    if payload.cloud_pool_ratio is not None:
        rec_patch["cloud_pool_ratio"] = float(payload.cloud_pool_ratio)

    patch: dict = {}
    if ds_patch:
        config.setdefault("data_source", {}).update(ds_patch)
        patch["data_source"] = ds_patch
    if rec_patch:
        config.setdefault("recommend", {}).update(rec_patch)
        patch["recommend"] = rec_patch

    if patch:
        save_user_config(patch)
        if getattr(request.app.state, "ncm_adapter", None) is not None and ("mode" in ds_patch or "ncm_transport" in ds_patch):
            try:
                request.app.state.ncm_adapter.close()
            except Exception:
                pass
            request.app.state.ncm_adapter = None

    return {"ok": True, "settings": get_settings(config)}
