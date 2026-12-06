"""模拟数据生成器：无需登录网易云即可体验完整推荐闭环。

生成 60 首“已收藏歌曲” + 80 首“未收藏候选歌曲”，覆盖华语/英语/日语/纯音乐、
民谣/摇滚/独立/R&B/电子/ACG 等风格，年代从 1980s 到 2020s，热度呈长尾分布。
其中刻意包含若干“同名不同版本（Live/伴奏）”的候选歌曲，用于验证严格去重。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

from app.db import Database
from app.models import LibraryEntry, Song
from app.utils import now_iso

SEED = 20240601

# (artist_id, name, tags, era, base_popularity)
ARTISTS: list[tuple[str, str, list[str], int, float]] = [
    ("a01", "周杰伦", ["华语", "流行", "R&B"], 2005, 95),
    ("a02", "五月天", ["华语", "摇滚", "流行"], 2008, 90),
    ("a03", "陈奕迅", ["粤语", "华语", "流行"], 2005, 88),
    ("a04", "房东的猫", ["民谣", "华语", "深夜"], 2017, 62),
    ("a05", "万能青年旅店", ["独立摇滚", "摇滚", "华语"], 2010, 70),
    ("a06", "李志", ["民谣", "独立", "华语"], 2010, 58),
    ("a07", "逃跑计划", ["摇滚", "华语", "通勤"], 2011, 66),
    ("a08", "郭顶", ["R&B", "华语", "深夜"], 2016, 64),
    ("a09", "告五人", ["流行", "独立", "华语"], 2019, 72),
    ("a10", "毛不易", ["民谣", "华语"], 2017, 68),
    ("a11", "邓紫棋", ["流行", "华语", "动感"], 2015, 86),
    ("a12", "王菲", ["华语", "流行", "粤语"], 2000, 84),
    ("a13", "新裤子", ["摇滚", "电子", "动感"], 2016, 60),
    ("a14", "棱镜", ["独立摇滚", "华语"], 2020, 55),
    ("a15", "米津玄師", ["日语", "流行"], 2018, 82),
    ("a16", "宇多田ヒカル", ["日语", "R&B"], 2000, 75),
    ("a17", "ヨルシカ", ["日语", "独立"], 2019, 70),
    ("a18", "久石譲", ["纯音乐", "器乐", "日语"], 2000, 78),
    ("a19", "Vaundy", ["日语", "流行"], 2021, 65),
    ("a20", "Coldplay", ["英语", "摇滚", "流行"], 2008, 92),
    ("a21", "Taylor Swift", ["英语", "流行"], 2015, 94),
    ("a22", "Radiohead", ["英语", "独立摇滚"], 2000, 76),
    ("a23", "Billie Eilish", ["英语", "流行", "电子"], 2019, 85),
    ("a24", "The Weeknd", ["英语", "R&B", "电子"], 2016, 88),
    ("a25", "Bonobo", ["电子", "纯音乐", "英语"], 2014, 40),
    ("a26", "Ólafur Arnalds", ["纯音乐", "器乐", "专注"], 2013, 45),
]

# 用户尚未收藏、但风格相近的“外圈”歌手（用于模拟发现新歌）
DISCOVERY_ARTISTS: list[tuple[str, str, list[str], int, float]] = [
    ("b01", "草東沒有派對", ["独立摇滚", "摇滚", "华语"], 2017, 66),
    ("b02", "落日飞车", ["独立", "华语", "深夜"], 2018, 58),
    ("b03", "陈粒", ["民谣", "独立", "华语"], 2015, 67),
    ("b04", "郑宜农", ["独立", "华语", "深夜"], 2019, 48),
    ("b05", "Deca Joins", ["独立摇滚", "华语"], 2019, 50),
    ("b06", "Men I Trust", ["英语", "独立", "深夜"], 2018, 44),
    ("b07", "Cigarettes After Sex", ["英语", "独立", "深夜"], 2017, 55),
    ("b08", "The 1975", ["英语", "摇滚", "电子"], 2016, 62),
    ("b09", "King Gnu", ["日语", "摇滚"], 2019, 68),
    ("b10", "Official髭男dism", ["日语", "流行"], 2019, 72),
    ("b11", "羊文学", ["日语", "独立"], 2020, 46),
    ("b12", "Lamp", ["日语", "独立", "深夜"], 2005, 38),
    ("b13", "坂本龍一", ["纯音乐", "器乐", "日语"], 1990, 60),
    ("b14", "Nujabes", ["电子", "纯音乐", "专注"], 2005, 52),
    ("b15", "Tizzy Bac", ["摇滚", "华语", "独立"], 2006, 42),
]

TITLE_POOLS: dict[str, list[str]] = {
    "zh": [
        "晴天", "夜曲", "稻香", "七里香", "突然好想你", "温柔", "倔强", "富士山下",
        "浮夸", "十年", "斑马斑马", "莉莉安", "杀死那个石家庄人", "秦皇岛", "关于郑州的记忆",
        "夜空中最亮的星", "水星记", "凄美地", "爱人错过", "消愁", "像我这样的人",
        "光年之外", "泡沫", "红豆", "匆匆那年", "你要跳舞吗", "没有理想的人不伤心",
        "总有一天你会出现在我身边", "以父之名", "简单爱", "喜帖街", "南方姑娘",
        "热河", "好想大声说爱你", "小情歌", "旅行的意义", "倔强的贝斯",
    ],
    "ja": [
        "Lemon", "打上花火", "夜に駆ける", "群青", "マリーゴールド", "First Love",
        "Automatic", "Flamingo", "怪獣の花唄", "踊り子", "春を告げる", "雨とカプチーノ",
        "あの夏へ", "Summer", "One Summer's Day", "花に亡霊", "ただ声一つ", "白日",
        "Pretender", "宿命", "炎", "残酷な天使のテーゼ", "真夜中のドア",
    ],
    "en": [
        "Yellow", "Fix You", "Viva La Vida", "The Scientist", "Sparks", "Anti-Hero",
        "Blank Space", "Cardigan", "Willow", "Creep", "Karma Police", "No Surprises",
        "High and Dry", "bad guy", "lovely", "everything i wanted", "Blinding Lights",
        "Save Your Tears", "Starboy", "Kerala", "Near Light", "Lag Fyrir Ömmu",
        "Experience", "Nuvole Bianche", "Divenire", "River Flows in You",
        "Cornfield Chase", "Time", "海の見える街",
    ],
}

PLAYLISTS = ["晚安曲", "通勤路上", "跑步 BPM180", "专注工作", "华语私藏", "日系循环"]
MOOD_TAGS = ["深夜", "通勤", "专注", "动感"]


def _artist_language(artist: tuple[str, str, list[str], int, float]) -> str:
    tags = artist[2]
    if "日语" in tags:
        return "ja"
    if "英语" in tags and "华语" not in tags:
        return "en"
    if "纯音乐" in tags and "华语" not in tags and "日语" not in tags:
        return "en"
    return "zh"


class _TitlePicker:
    """按歌手轮转分配歌名，保证同一歌手不重复用同一首歌名。"""

    def __init__(self) -> None:
        self._cursor: dict[str, int] = {}

    def pick(self, artist: tuple[str, str, list[str], int, float]) -> str:
        lang = _artist_language(artist)
        pool = TITLE_POOLS[lang]
        cursor = self._cursor.get(artist[0], 0) + int(artist[4]) % len(pool)
        cursor %= len(pool)
        self._cursor[artist[0]] = cursor + 1
        return pool[cursor]


def _make_song(
    song_id: str,
    name: str,
    artist: tuple[str, str, list[str], int, float],
    rng: random.Random,
    *,
    source: str,
    extra_tags: list[str] | None = None,
) -> Song:
    year = artist[3] + rng.randint(-6, 8)
    year = max(1985, min(2025, year))
    tags = list(artist[2])
    for tag in extra_tags or []:
        if tag not in tags:
            tags.append(tag)
    return Song(
        song_id=song_id,
        name=name,
        artist_ids=[artist[0]],
        artist_names=[artist[1]],
        album_name=f"{artist[1]} 作品集",
        publish_year=year,
        duration_ms=rng.randint(150, 330) * 1000,
        tags=tags,
        popularity=round(max(1.0, min(100.0, artist[4] + rng.gauss(0, 14))), 1),
        source=source,  # type: ignore[arg-type]
        updated_at=now_iso(),
    )


def _days_ago(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def seed_mock_data(
    db: Database,
    favorites: int = 60,
    candidates: int = 80,
    reset: bool = True,
) -> dict[str, int]:
    """写入模拟数据，返回各类数量统计。"""
    rng = random.Random(SEED)
    picker = _TitlePicker()
    if reset:
        db.clear()

    zipf_weights = [1.0 / (rank + 1) ** 0.85 for rank in range(len(ARTISTS))]
    songs: list[Song] = []
    entries: list[LibraryEntry] = []
    seen: set[str] = set()

    # ---------------- 已收藏歌曲 ----------------
    for index in range(favorites):
        artist = rng.choices(ARTISTS, weights=zipf_weights, k=1)[0]
        name = picker.pick(artist)
        while f"{artist[1]}:{name}" in seen:
            name = picker.pick(artist)
        seen.add(f"{artist[1]}:{name}")
        mood = [rng.choice(MOOD_TAGS)] if rng.random() < 0.55 else []
        song = _make_song(f"mock_fav_{index + 1:03d}", name, artist, rng, source="ncm_fav", extra_tags=mood)
        songs.append(song)

        roll = rng.random()
        if roll < 0.2:
            play_count = rng.randint(50, 400)
        elif roll < 0.6:
            play_count = rng.randint(5, 50)
        else:
            play_count = rng.randint(0, 5)
        playlists = [rng.choice(PLAYLISTS)] if rng.random() < 0.45 else []
        entries.append(
            LibraryEntry(
                song_id=song.song_id,
                is_favorite=True,
                playlist_names=playlists,
                play_count=play_count,
                added_at=_days_ago(rng.uniform(20, 1300)),
            )
        )

    # ---------------- 未收藏候选池 ----------------
    all_artists = ARTISTS + DISCOVERY_ARTISTS
    discovery_weights = [
        2.4 if artist in ARTISTS else 1.0 for artist in all_artists
    ]
    candidate_songs: list[Song] = []
    favorite_by_artist: dict[str, list[Song]] = {}
    for song in songs:
        favorite_by_artist.setdefault(song.artist_ids[0], []).append(song)

    # 预留 6 首给“同名不同版本”去重测试，保证候选池总数等于 candidates
    base_candidates = max(0, candidates - 6)
    for index in range(base_candidates):
        artist = rng.choices(all_artists, weights=discovery_weights, k=1)[0]
        name = picker.pick(artist)
        mood = [rng.choice(MOOD_TAGS)] if rng.random() < 0.6 else []
        candidate_songs.append(
            _make_song(f"mock_cand_{index + 1:03d}", name, artist, rng, source="ncm_candidate", extra_tags=mood)
        )

    # 刻意构造 6 首“同名同歌手”的不同版本，验证跨版本去重（必须被排除）
    fav_with_versions = [s for s in songs if s.artist_ids[0] in favorite_by_artist][:6]
    suffixes = [" (Live)", "（伴奏）", " (Remix)", " - 现场版", " (Acoustic)", " (Cover)"]
    for order, song in enumerate(fav_with_versions):
        artist = next(a for a in ARTISTS if a[0] == song.artist_ids[0])
        dup = _make_song(
            f"mock_dup_{order + 1:02d}",
            f"{song.name}{suffixes[order % len(suffixes)]}",
            artist,
            rng,
            source="ncm_candidate",
        )
        dup.publish_year = song.publish_year
        candidate_songs.append(dup)

    db.upsert_songs(songs + candidate_songs)
    db.upsert_library_entries(entries)
    db.save_profile("last_sync_at", now_iso())
    db.save_profile("mock_seeded_at", now_iso())

    return {
        "favorites": len(songs),
        "candidates": len(candidate_songs),
        "library": db.count_library(),
    }
