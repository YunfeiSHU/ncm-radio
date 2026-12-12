import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Heart,
  Minus,
  Moon,
  Pause,
  Play,
  RefreshCw,
  Settings,
  SkipForward,
  Sun,
  X,
} from "lucide-react";
import type {
  FeedbackResponse,
  NcmAccountStatus,
  PresetKey,
  ProfileOverrides,
  ProfileSummary,
  RecommendedSong,
  SettingsInfo,
  StatusInfo,
  TrackMode,
} from "./types";
import { MirrorDuskBackdrop } from "./components/MirrorDuskBackdrop";
import { PersonaRadar } from "./components/PersonaRadar";
import { StardustScrubber } from "./components/StardustScrubber";
import { SmoothAudioTracker, type AudioEnergy } from "./utils/audioAnalyser";
import {
  extractCoverPalette,
  fallbackPaletteFor,
  type CoverPalette,
} from "./utils/coverPalette";

const COMPACT_HEIGHT = 176;
const SETTINGS_HEIGHT = 448;

const EMPTY_OVERRIDES: ProfileOverrides = {
  pin_tags: [],
  ban_tags: [],
  pin_artists: [],
  ban_artists: [],
};

const PRESETS: Record<
  Exclude<PresetKey, "custom">,
  { label: string; explore: number; balance: number; niche: number; cloud: number }
> = {
  comfort: { label: "舒适", explore: 0.05, balance: 0.25, niche: 0.35, cloud: 0.25 },
  balanced: { label: "均衡", explore: 0.2, balance: 0.5, niche: 0.6, cloud: 0.4 },
  dig: { label: "挖宝", explore: 0.65, balance: 0.8, niche: 0.85, cloud: 0.55 },
  retro: { label: "怀旧", explore: 0.15, balance: 0.45, niche: 0.5, cloud: 0.3 },
};

function fmtTime(sec: number): string {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function coverFallbackGradient(seed: string): string {
  let h = 0;
  for (let i = 0; i < seed.length; i += 1) {
    h = (h * 31 + seed.charCodeAt(i)) % 360;
  }
  return `linear-gradient(135deg, hsl(${h}, 52%, 72%), hsl(${(h + 36) % 360}, 48%, 58%))`;
}

function coverUrlFor(song: RecommendedSong | null): string {
  if (!song) return "";
  if (song.song_id && /^\d+$/.test(song.song_id)) {
    return `/api/ncm/cover/${encodeURIComponent(song.song_id)}`;
  }
  return song.cover_url || "";
}

function streamUrlFor(song: RecommendedSong): string {
  return song.local_path || song.source === "local_file"
    ? `/api/local/audio/${encodeURIComponent(song.song_id)}`
    : `/api/ncm/stream/${encodeURIComponent(song.song_id)}`;
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch {
      // ignore json parse failure
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export default function App() {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const failStreakRef = useRef(0);
  const retryRef = useRef<{ songId: string; count: number }>({ songId: "", count: 0 });

  const [theme, setTheme] = useState<"dark" | "light">(() =>
    localStorage.getItem("ncmradio_theme") === "dark" ? "dark" : "light"
  );
  const [mode, setMode] = useState<TrackMode>("discovery");
  const [queue, setQueue] = useState<RecommendedSong[]>([]);
  const [index, setIndex] = useState<number>(-1);
  const [nowSong, setNowSong] = useState<RecommendedSong | null>(null);
  const [hasActiveTrack, setHasActiveTrack] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [curTime, setCurTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [seeking, setSeeking] = useState(false);
  const [volume, setVolume] = useState<number>(() => {
    const saved = Number(localStorage.getItem("ncmradio_vol"));
    return Number.isFinite(saved) && saved >= 0 && saved <= 100 ? saved : 85;
  });
  const [muted, setMuted] = useState(false);

  const [palette, setPalette] = useState<CoverPalette>({
    primary: [137, 162, 200],
    secondary: [230, 152, 144],
  });
  const [coverBroken, setCoverBroken] = useState(false);
  const [toast, setToast] = useState("");

  const trackerRef = useRef<SmoothAudioTracker | null>(null);
  const energyRef = useRef<AudioEnergy>({
    bass: 0,
    mid: 0,
    treble: 0,
    overall: 0,
    hasLiveSignal: false,
  });
  const eqBarRefs = useRef<Array<HTMLSpanElement | null>>([]);

  // Desktop, M2 Drawer & Tuning / Persona State
  const [isDesktop, setIsDesktop] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<"tune" | "face" | "account">("tune");
  const [status, setStatus] = useState<StatusInfo | null>(null);
  const [ncmStatus, setNcmStatus] = useState<NcmAccountStatus | null>(null);
  const [profile, setProfile] = useState<ProfileSummary | null>(null);
  const [exploreRate, setExploreRate] = useState(0.2);
  const [preset, setPreset] = useState<PresetKey>("balanced");
  const [artistTagBalance, setArtistTagBalance] = useState(0.5);
  const [nicheBias, setNicheBias] = useState(0.6);
  const [cloudPoolRatio, setCloudPoolRatio] = useState(0.4);
  const [dataSourceMode, setDataSourceMode] = useState<"ncm" | "local_dir" | "mock">("ncm");
  const [localDir, setLocalDir] = useState("");
  const [authTab, setAuthTab] = useState<"cookie" | "uid">("cookie");
  const [authInput, setAuthInput] = useState("");
  const [syncing, setSyncing] = useState(false);

  const stateRef = useRef({
    mode,
    queue,
    index,
    nowSong,
    hasActiveTrack,
    playing,
    exploreRate,
    settingsOpen,
  });
  stateRef.current = {
    mode,
    queue,
    index,
    nowSong,
    hasActiveTrack,
    playing,
    exploreRate,
    settingsOpen,
  };

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToast(""), 2400);
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("ncmradio_theme", theme);
  }, [theme]);

  useEffect(() => {
    if (!audioRef.current) return;
    audioRef.current.volume = volume / 100;
    audioRef.current.muted = muted;
    localStorage.setItem("ncmradio_vol", String(volume));
  }, [volume, muted]);

  // 60fps soothing audio-reactive loop for equalizer bars
  useEffect(() => {
    if (!trackerRef.current) {
      trackerRef.current = new SmoothAudioTracker();
    }
    let rafId = 0;
    let lastTs = performance.now();
    let eqPhase = 0;

    const tick = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - lastTs) / 1000));
      lastTs = now;

      const tracker = trackerRef.current!;
      const e = tracker.sample(audioRef.current, playing, dt);
      energyRef.current = e;

      if (playing) {
        eqPhase += dt * 2.1;
      }

      const bandValues = [
        e.bass,
        e.mid,
        e.bass * 0.45 + e.treble * 0.55,
      ];
      eqBarRefs.current.forEach((el, idx) => {
        if (!el) return;
        if (!playing) {
          el.style.transform = "scaleY(0.32)";
          return;
        }
        const wave = 0.5 + 0.5 * Math.sin(eqPhase + idx * 1.15);
        const val = bandValues[idx % bandValues.length];
        const scale = Math.min(1, Math.max(0.3, 0.3 + val * 0.44 + wave * 0.26));
        el.style.transform = `scaleY(${scale.toFixed(3)})`;
      });

      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(rafId);
  }, [playing]);

  const desktopApi = useCallback(
    () => (window.pywebview && window.pywebview.api ? window.pywebview.api : null),
    []
  );

  const toggleSettings = useCallback(
    (force?: boolean) => {
      setSettingsOpen((prev) => {
        const next = typeof force === "boolean" ? force : !prev;
        const api = desktopApi();
        api?.set_window_height?.(next ? SETTINGS_HEIGHT : COMPACT_HEIGHT).catch(() => {});
        return next;
      });
    },
    [desktopApi]
  );

  const loadQueue = useCallback(
    async (
      targetMode: TrackMode,
      opts: { autoPlay?: boolean; preserveCurrent?: boolean; rate?: number } = {}
    ) => {
      const rate = opts.rate ?? stateRef.current.exploreRate;
      const url =
        targetMode === "discovery"
          ? `/api/recommend/discovery?limit=12&explore_rate=${rate}`
          : `/api/recommend/collected?limit=12&mode=heard`;
      try {
        const songs = (await apiFetch<RecommendedSong[]>(url)) || [];
        setQueue(songs);
        if (opts.preserveCurrent && stateRef.current.nowSong) {
          const matchedIdx = songs.findIndex(
            (s) => s.song_id === stateRef.current.nowSong?.song_id
          );
          setIndex(matchedIdx);
          return songs;
        }
        const firstIdx = songs.length ? 0 : -1;
        setIndex(firstIdx);
        setNowSong(firstIdx >= 0 ? songs[0] : null);
        if (opts.autoPlay && firstIdx >= 0) {
          await playSongObject(songs[0], firstIdx);
        }
        return songs;
      } catch (err) {
        showToast(`加载失败：${(err as Error).message}`);
        return [];
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [showToast]
  );

  const sendFeedback = useCallback(
    async (song: RecommendedSong, action: "like" | "unlike" | "play" | "skip" | "dislike") => {
      try {
        return await apiFetch<FeedbackResponse>("/api/feedback", {
          method: "POST",
          body: JSON.stringify({
            song_id: song.song_id,
            track_type: song.track_type,
            action,
          }),
        });
      } catch {
        return null;
      }
    },
    []
  );

  const resumeCurrentTrack = useCallback((song: RecommendedSong, resumeAt: number) => {
    const audio = audioRef.current;
    if (!audio) return;
    const baseUrl = streamUrlFor(song);
    const sep = baseUrl.includes("?") ? "&" : "?";
    const onMeta = () => {
      if (stateRef.current.nowSong?.song_id !== song.song_id) return;
      if (resumeAt > 0 && Number.isFinite(audio.duration) && resumeAt < audio.duration - 1) {
        audio.currentTime = resumeAt;
      }
      audio
        .play()
        .then(() => {
          setPlaying(true);
        })
        .catch(() => {
          setPlaying(false);
        });
    };
    audio.addEventListener("loadedmetadata", onMeta, { once: true });
    audio.src = `${baseUrl}${sep}retry=1&t=${Date.now()}`;
    audio.load();
  }, []);

  const playSongObject = useCallback(
    async (song: RecommendedSong, idx: number) => {
      const audio = audioRef.current;
      if (!audio) return;
      retryRef.current = { songId: song.song_id, count: 0 };
      setIndex(idx);
      setNowSong(song);
      setCoverBroken(false);
      setPalette(fallbackPaletteFor(song.name || "NCM"));
      setCurTime(0);
      setDuration(song.duration_ms ? song.duration_ms / 1000 : 0);

      if (!trackerRef.current) trackerRef.current = new SmoothAudioTracker();
      trackerRef.current.ensureConnected(audio);

      audio.src = streamUrlFor(song);
      try {
        await audio.play();
        failStreakRef.current = 0;
        setHasActiveTrack(true);
        setPlaying(true);
        sendFeedback(song, "play");
      } catch {
        setPlaying(false);
      }
    },
    [sendFeedback]
  );

  const playNext = useCallback(async () => {
    const { queue: q, index: idx, mode: m } = stateRef.current;
    if (idx + 1 < q.length) {
      const nextIdx = idx + 1;
      await playSongObject(q[nextIdx], nextIdx);
    } else {
      await loadQueue(m, { autoPlay: true, preserveCurrent: false });
    }
  }, [loadQueue, playSongObject]);

  const handleTogglePlay = useCallback(async () => {
    const audio = audioRef.current;
    const { nowSong: cur, index: idx, mode: m } = stateRef.current;
    if (!cur) {
      await loadQueue(m, { autoPlay: true });
      return;
    }
    if (!audio) return;
    if (!audio.src) {
      await playSongObject(cur, idx >= 0 ? idx : 0);
      return;
    }
    if (audio.paused) {
      if (!trackerRef.current) trackerRef.current = new SmoothAudioTracker();
      trackerRef.current.ensureConnected(audio);
      audio.play().catch(() => playSongObject(cur, idx >= 0 ? idx : 0));
    } else {
      audio.pause();
    }
  }, [loadQueue, playSongObject]);

  const handleNext = useCallback(async () => {
    const cur = stateRef.current.nowSong;
    if (cur) sendFeedback(cur, "skip");
    await playNext();
  }, [playNext, sendFeedback]);

  const refreshProfile = useCallback(async () => {
    try {
      const p = await apiFetch<ProfileSummary>("/api/profile");
      setProfile(p);
      return p;
    } catch {
      return null;
    }
  }, []);

  const handleLikeToggle = useCallback(async () => {
    const cur = stateRef.current.nowSong;
    if (!cur) return;
    const nextFav = !cur.is_favorite;
    const action = nextFav ? "like" : "unlike";
    const updated = { ...cur, is_favorite: nextFav };
    setNowSong(updated);
    setQueue((prev) =>
      prev.map((s) => (s.song_id === cur.song_id ? { ...s, is_favorite: nextFav } : s))
    );
    const res = await sendFeedback(cur, action);
    if (res?.message) showToast(res.message);
    else showToast(nextFav ? "已喜欢" : "已取消喜欢");
    refreshProfile();
  }, [refreshProfile, sendFeedback, showToast]);

  const handleDislike = useCallback(async () => {
    const cur = stateRef.current.nowSong;
    if (!cur) return;
    const res = await sendFeedback(cur, "dislike");
    showToast(res?.ncm_synced ? "已拉黑并同步网易云" : "已永久拉黑，切下一首");
    refreshProfile();
    const { queue: q, index: idx, mode: m } = stateRef.current;
    const nextQueue = q.filter((s) => s.song_id !== cur.song_id);
    setQueue(nextQueue);
    if (nextQueue.length === 0) {
      await loadQueue(m, { autoPlay: true });
    } else {
      const nextIdx = idx >= 0 ? Math.min(idx, nextQueue.length - 1) : 0;
      await playSongObject(nextQueue[nextIdx], nextIdx);
    }
  }, [loadQueue, playSongObject, refreshProfile, sendFeedback, showToast]);

  const handleSwitchMode = useCallback(async () => {
    const nextMode: TrackMode = stateRef.current.mode === "discovery" ? "heard" : "discovery";
    setMode(nextMode);
    const keepCurrent = stateRef.current.hasActiveTrack;
    await loadQueue(nextMode, { autoPlay: false, preserveCurrent: keepCurrent });
    if (keepCurrent) {
      showToast(nextMode === "discovery" ? "下一首起播放发现新歌" : "下一首起播放听过的歌");
    }
  }, [loadQueue, showToast]);

  const refreshStatus = useCallback(async () => {
    try {
      const [st, ncm, cfg, prof] = await Promise.all([
        apiFetch<StatusInfo>("/api/status"),
        apiFetch<NcmAccountStatus>("/api/ncm/status").catch(() => null),
        apiFetch<SettingsInfo>("/api/settings").catch(() => null),
        apiFetch<ProfileSummary>("/api/profile").catch(() => null),
      ]);
      setStatus(st);
      setNcmStatus(ncm);
      if (prof) {
        setProfile(prof);
      }
      if (cfg) {
        setExploreRate(cfg.explore_rate ?? 0.2);
        setDataSourceMode(cfg.mode ?? "ncm");
        setLocalDir(cfg.local_music_dir ?? "");
        setPreset(cfg.preset ?? "balanced");
        setArtistTagBalance(cfg.artist_tag_balance ?? 0.5);
        setCloudPoolRatio(cfg.cloud_pool_ratio ?? 0.4);
        if (cfg.niche_bias !== null && cfg.niche_bias !== undefined) {
          setNicheBias(cfg.niche_bias);
        } else if (prof?.popularity_pref) {
          setNicheBias(prof.popularity_pref.niche_index);
        }
      }
      if (!stateRef.current.queue.length && st.library_count > 0) {
        await loadQueue(stateRef.current.mode, {
          autoPlay: false,
          preserveCurrent: stateRef.current.hasActiveTrack,
        });
      }
    } catch {
      showToast("后端服务连接异常");
    }
  }, [loadQueue, showToast]);

  // Report now playing to system tray
  useEffect(() => {
    if (!nowSong) return;
    const artists = nowSong.artist_names.join(" / ") || "未知歌手";
    document.title = `${nowSong.name} - ${artists}`;
    desktopApi()?.report_now_playing(nowSong.name, artists).catch(() => {});
  }, [nowSong, desktopApi]);

  // Desktop bridge init
  useEffect(() => {
    const initBridge = () => {
      const api = desktopApi();
      if (api) {
        setIsDesktop(true);
        api
          .set_window_height?.(
            stateRef.current.settingsOpen ? SETTINGS_HEIGHT : COMPACT_HEIGHT
          )
          .catch(() => {});
      }
    };
    window.addEventListener("pywebviewready", initBridge);
    if (desktopApi()) initBridge();
    return () => window.removeEventListener("pywebviewready", initBridge);
  }, [desktopApi]);

  // Expose global actions for tray & global hotkeys
  useEffect(() => {
    window.ncmRadio = {
      togglePlay: () => handleTogglePlay(),
      next: () => handleNext(),
      like: () => handleLikeToggle(),
      reload: () => loadQueue(stateRef.current.mode, { autoPlay: true }),
      openSettings: () => toggleSettings(true),
      refreshStatus: () => refreshStatus(),
    };
  }, [handleLikeToggle, handleNext, handleTogglePlay, loadQueue, refreshStatus, toggleSettings]);

  // Keyboard shortcuts
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" && (e.target as HTMLInputElement).type !== "range") return;
      if (e.code === "Space") {
        e.preventDefault();
        handleTogglePlay();
      } else if (
        e.code === "ArrowRight" &&
        audioRef.current?.src &&
        Number.isFinite(audioRef.current.duration)
      ) {
        audioRef.current.currentTime = Math.min(
          audioRef.current.duration,
          audioRef.current.currentTime + 5
        );
      } else if (e.code === "ArrowLeft" && audioRef.current?.src) {
        audioRef.current.currentTime = Math.max(0, audioRef.current.currentTime - 5);
      } else if (e.key === "n" || e.key === "N") {
        handleNext();
      } else if (e.key === "l" || e.key === "L") {
        handleLikeToggle();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [handleLikeToggle, handleNext, handleTogglePlay]);

  // Initial load
  useEffect(() => {
    refreshStatus().then(() => {
      if (!stateRef.current.queue.length) {
        loadQueue(stateRef.current.mode, { autoPlay: false });
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleCoverLoad = (img: HTMLImageElement) => {
    const extracted = extractCoverPalette(img);
    if (extracted) {
      setPalette(extracted);
    }
  };

  const handleSyncLibrary = async () => {
    setSyncing(true);
    try {
      const payload =
        dataSourceMode === "local_dir" && localDir.trim()
          ? { local_dir: localDir.trim() }
          : {};
      const res = await apiFetch<{ ok: boolean; message: string }>("/api/sync", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast(res.message || (res.ok ? "同步完成" : "同步失败"));
      await refreshStatus();
      await loadQueue(stateRef.current.mode, {
        autoPlay: false,
        preserveCurrent: stateRef.current.hasActiveTrack,
      });
    } catch (err) {
      showToast(`同步失败：${(err as Error).message}`);
    } finally {
      setSyncing(false);
    }
  };

  const handleBindAccount = async () => {
    const raw = authInput.trim();
    if (!raw) {
      showToast(authTab === "cookie" ? "请先粘贴 Cookie" : "请先粘贴主页链接或 UID");
      return;
    }
    setSyncing(true);
    try {
      const endpoint = authTab === "cookie" ? "/api/ncm/cookie" : "/api/ncm/uid";
      const body = authTab === "cookie" ? { cookie: raw } : { uid_or_link: raw };
      const res = await apiFetch<NcmAccountStatus>(endpoint, {
        method: "POST",
        body: JSON.stringify(body),
      });
      showToast(res.message || (res.logged_in ? "绑定成功" : "绑定失败"));
      if (res.logged_in) {
        setAuthInput("");
        await handleSyncLibrary();
      }
    } catch (err) {
      showToast(`绑定失败：${(err as Error).message}`);
    } finally {
      setSyncing(false);
    }
  };

  const saveRecommendSettings = async (
    patch: {
      mode?: "ncm" | "local_dir" | "mock";
      explore_rate?: number;
      preset?: PresetKey;
      artist_tag_balance?: number;
      niche_bias?: number;
      cloud_pool_ratio?: number;
    },
    refreshUpcoming = false
  ) => {
    if (patch.mode !== undefined) setDataSourceMode(patch.mode);
    if (patch.explore_rate !== undefined) setExploreRate(patch.explore_rate);
    if (patch.preset !== undefined) setPreset(patch.preset);
    if (patch.artist_tag_balance !== undefined) setArtistTagBalance(patch.artist_tag_balance);
    if (patch.niche_bias !== undefined) setNicheBias(patch.niche_bias);
    if (patch.cloud_pool_ratio !== undefined) setCloudPoolRatio(patch.cloud_pool_ratio);

    try {
      await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          ...patch,
          local_music_dir: localDir.trim(),
        }),
      });
      if (patch.mode !== undefined) {
        await refreshStatus();
      }
      if (refreshUpcoming) {
        await loadQueue(stateRef.current.mode, {
          autoPlay: false,
          preserveCurrent: stateRef.current.hasActiveTrack,
          rate: patch.explore_rate ?? stateRef.current.exploreRate,
        });
      }
    } catch {
      // ignore
    }
  };

  const applyPreset = (key: Exclude<PresetKey, "custom">) => {
    const cfg = PRESETS[key];
    saveRecommendSettings(
      {
        preset: key,
        explore_rate: cfg.explore,
        artist_tag_balance: cfg.balance,
        niche_bias: cfg.niche,
        cloud_pool_ratio: cfg.cloud,
      },
      true
    );
    showToast(`已切换「${cfg.label}」调音`);
  };

  const handleGeneOverride = async (kind: "tag" | "artist", value: string) => {
    const overrides = profile?.overrides ?? EMPTY_OVERRIDES;
    const pinned = kind === "tag" ? overrides.pin_tags : overrides.pin_artists;
    const banned = kind === "tag" ? overrides.ban_tags : overrides.ban_artists;
    const action = pinned.includes(value) ? "ban" : banned.includes(value) ? "clear" : "pin";
    try {
      const updated = await apiFetch<ProfileSummary>("/api/profile/override", {
        method: "POST",
        body: JSON.stringify({ kind, value, action }),
      });
      setProfile(updated);
      showToast(
        action === "pin"
          ? `已强化「${value}」`
          : action === "ban"
            ? `已屏蔽「${value}」`
            : `已恢复「${value}」`
      );
      if (stateRef.current.mode === "discovery") {
        await loadQueue("discovery", {
          autoPlay: false,
          preserveCurrent: stateRef.current.hasActiveTrack,
        });
      }
    } catch (err) {
      showToast(`脸谱更新失败：${(err as Error).message}`);
    }
  };

  const srcCover = coverUrlFor(nowSong);
  const progressPct = duration > 0 ? Math.min(100, Math.max(0, (curTime / duration) * 100)) : 0;
  const artistsText =
    nowSong?.artist_names?.join(" / ") ||
    (status?.library_count === 0 ? "点右上角 ⚙ 绑定网易云" : "点击播放开始听歌");
  const isCookieSync = ncmStatus?.logged_in && ncmStatus.auth_mode === "cookie";
  const overrides = profile?.overrides ?? EMPTY_OVERRIDES;
  const topTags = profile?.top_tags ?? [];
  const topArtists = profile?.top_artists ?? [];
  const faceChips: Array<{ kind: "tag" | "artist"; value: string }> = [
    ...topTags.slice(0, 4).map((t) => ({ kind: "tag" as const, value: t.tag })),
    ...topArtists.slice(0, 2).map((a) => ({ kind: "artist" as const, value: a.name })),
  ];
  for (const tag of [...overrides.pin_tags, ...overrides.ban_tags]) {
    if (!faceChips.some((c) => c.kind === "tag" && c.value === tag)) {
      faceChips.push({ kind: "tag", value: tag });
    }
  }
  for (const artist of [...overrides.pin_artists, ...overrides.ban_artists]) {
    if (!faceChips.some((c) => c.kind === "artist" && c.value === artist)) {
      faceChips.push({ kind: "artist", value: artist });
    }
  }

  const drawerHint =
    drawerTab === "face"
      ? "轻点基因可微调"
      : drawerTab === "tune"
        ? "松手即同步生效"
        : `库 ${status?.library_count ?? 0} · 新 ${status?.candidate_count ?? 0}`;

  return (
    <div
      className={`relative w-full h-full flex flex-col overflow-hidden ${
        playing ? "" : "motion-paused"
      }`}
      style={{
        background: "var(--bg-card)",
        color: "var(--text-main)",
      }}
    >
      <MirrorDuskBackdrop expanded={settingsOpen} theme={theme} palette={palette} />

      <audio
        ref={audioRef}
        preload="none"
        onTimeUpdate={() => {
          const audio = audioRef.current;
          if (!audio || seeking) return;
          setCurTime(audio.currentTime);
          if (Number.isFinite(audio.duration) && audio.duration > 0) {
            setDuration(audio.duration);
          }
        }}
        onPlay={() => {
          setHasActiveTrack(true);
          setPlaying(true);
        }}
        onPause={() => setPlaying(false)}
        onEnded={() => {
          const audio = audioRef.current;
          const cur = stateRef.current.nowSong;
          if (audio && cur && cur.duration_ms > 45000 && Number.isFinite(audio.duration)) {
            if (audio.duration > 10 && audio.duration < cur.duration_ms / 1000 - 15) {
              showToast(`《${cur.name}》为试听片段，自动切下一首`);
              playNext();
              return;
            }
            if (
              audio.currentTime > 3 &&
              audio.currentTime < audio.duration - 5 &&
              retryRef.current.songId === cur.song_id &&
              retryRef.current.count < 1
            ) {
              retryRef.current.count += 1;
              showToast("音频流意外中断，正在恢复播放…");
              resumeCurrentTrack(cur, Math.max(0, audio.currentTime - 1));
              return;
            }
          }
          playNext();
        }}
        onError={() => {
          const cur = stateRef.current.nowSong;
          if (!cur) return;
          const audio = audioRef.current;
          if (audio && retryRef.current.songId === cur.song_id && retryRef.current.count < 1) {
            retryRef.current.count += 1;
            const resumeAt = Math.max(0, audio.currentTime - 1);
            showToast("连接波动，正在恢复播放…");
            resumeCurrentTrack(cur, resumeAt);
            return;
          }
          setPlaying(false);
          failStreakRef.current += 1;
          if (failStreakRef.current <= 3) {
            showToast(`《${cur.name}》受限，自动切下一首`);
            window.setTimeout(() => playNext(), 500);
          } else {
            showToast("连续多首无法播放，请检查网络");
          }
        }}
      />

      {/* Main 360x176 Player Area (Style C) */}
      <div className="relative z-10 h-[176px] shrink-0 pt-[17px] pb-[19px] px-[20px] flex items-center gap-3.5">
        {/* Left: 80x80 Micro-Tilted Cover Frame with Glass Sheen */}
        <div
          className="pywebview-drag-region relative w-[80px] h-[80px] shrink-0 -rotate-[1.8deg] border shadow-md overflow-hidden flex items-center justify-center cursor-move"
          style={{
            borderColor: "var(--ink-line)",
            background: coverFallbackGradient(nowSong?.name || "NCM"),
          }}
        >
          <AnimatePresence mode="wait">
            {srcCover && !coverBroken ? (
              <motion.img
                key={srcCover}
                src={srcCover}
                alt=""
                initial={{ opacity: 0, scale: 0.95 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.24 }}
                onLoad={(e) => handleCoverLoad(e.currentTarget)}
                onError={() => setCoverBroken(true)}
                className="w-full h-full object-cover pointer-events-none"
              />
            ) : (
              <motion.span
                key="fallback"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                className="text-white/90 text-xl font-bold pointer-events-none"
              >
                ♫
              </motion.span>
            )}
          </AnimatePresence>
          <svg
            viewBox="0 0 80 80"
            className="pointer-events-none absolute inset-0 w-full h-full"
            aria-hidden="true"
          >
            <polygon points="30,0 52,0 16,80 0,80" fill="#FFFFFF" opacity="0.22" />
          </svg>
        </div>

        {/* Right: Title/Controls, Scrubber, Playback Bar */}
        <div className="min-w-0 flex-1 h-[120px] flex flex-col justify-between">
          <div className="flex items-start justify-between gap-1.5">
            <div className="pywebview-drag-region min-w-0 flex-1 pr-1 cursor-move">
              <h1 className="text-[14px] font-semibold leading-tight truncate">
                {nowSong ? nowSong.name : "网易云随心听"}
              </h1>
              <p className="text-[12px] truncate mt-0.5" style={{ color: "var(--text-muted)" }}>
                {artistsText}
              </p>
            </div>

            <div className="flex items-center gap-0.5 shrink-0">
              <button
                type="button"
                onClick={handleSwitchMode}
                title="切换推荐模式（不打断当前播放）"
                className="px-2 py-0.5 rounded-full text-[11px] font-medium transition active:scale-95 border flex items-center gap-1 cursor-pointer"
                style={{
                  background: "var(--surface)",
                  borderColor: "var(--border-subtle)",
                  color: "var(--text-main)",
                }}
              >
                <span className="inline-flex items-end gap-[2px] h-2.5" aria-hidden="true">
                  {["var(--cool)", "var(--accent)", "var(--cool)"].map((col, i) => (
                    <span
                      key={i}
                      ref={(el) => {
                        eqBarRefs.current[i] = el;
                      }}
                      className="w-[1.8px] h-full rounded-full origin-bottom block"
                      style={{
                        background: col,
                        transform: "scaleY(0.32)",
                      }}
                    />
                  ))}
                </span>
                <span>{mode === "discovery" ? "新歌" : "听过"}</span>
              </button>
              <button
                type="button"
                onClick={() => toggleSettings()}
                title="调参、脸谱与账号"
                aria-label="展开或收起控制抽屉"
                className={`w-6 h-6 rounded-full flex items-center justify-center transition cursor-pointer ${
                  settingsOpen ? "rotate-45" : "opacity-70 hover:opacity-100"
                }`}
                style={settingsOpen ? { color: "var(--active-tab)" } : undefined}
              >
                <Settings className="w-3.5 h-3.5" />
              </button>
              {isDesktop && (
                <button
                  type="button"
                  onClick={() => desktopApi()?.hide_window()}
                  title="最小化到托盘 (Ctrl+Alt+M 呼出)"
                  aria-label="最小化到托盘"
                  className="w-6 h-6 rounded-full flex items-center justify-center opacity-65 hover:opacity-100 transition cursor-pointer"
                >
                  <Minus className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <div>
              <StardustScrubber
                progressPct={progressPct}
                playing={playing}
                theme={theme}
                palette={palette}
                energyRef={energyRef}
                onSeekStart={(ratio) => {
                  setSeeking(true);
                  if (duration > 0) setCurTime(ratio * duration);
                }}
                onSeekMove={(ratio) => {
                  if (duration > 0) setCurTime(ratio * duration);
                }}
                onSeekCommit={(ratio) => {
                  const audio = audioRef.current;
                  if (audio && Number.isFinite(audio.duration) && audio.duration > 0) {
                    audio.currentTime = ratio * audio.duration;
                    setCurTime(audio.currentTime);
                  } else if (duration > 0) {
                    setCurTime(ratio * duration);
                  }
                  setSeeking(false);
                }}
              />
              <div
                className="flex justify-between text-[11px] font-mono tabular-nums leading-none"
                style={{ color: "var(--text-muted)" }}
              >
                <span>{fmtTime(curTime)}</span>
                <span>{fmtTime(duration)}</span>
              </div>
            </div>

            <div className="flex items-center justify-between" style={{ color: "var(--ink-line)" }}>
              <button
                type="button"
                onClick={handleDislike}
                title="不喜欢（本地拉黑并同步网易云不再推荐）"
                aria-label="不喜欢"
                className="w-7 h-7 rounded-full flex items-center justify-center opacity-75 hover:opacity-100 transition active:scale-90 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" />
              </button>

              <div className="flex items-center gap-2.5">
                <motion.button
                  type="button"
                  whileTap={{ scale: 0.85 }}
                  onClick={handleLikeToggle}
                  title={nowSong?.is_favorite ? "取消红心（同步网易云）" : "喜欢红心（同步网易云）"}
                  aria-label="喜欢红心"
                  className="w-7 h-7 rounded-full flex items-center justify-center transition cursor-pointer"
                >
                  <Heart
                    className={`w-4 h-4 transition-colors ${
                      nowSong?.is_favorite
                        ? "fill-[#e69890] text-[#4a3a3a] dark:text-[#e6d8d3]"
                        : "opacity-80 hover:opacity-100"
                    }`}
                  />
                </motion.button>

                <motion.button
                  type="button"
                  whileTap={{ scale: 0.92 }}
                  onClick={handleTogglePlay}
                  title={playing ? "暂停 (Space)" : "播放 (Space)"}
                  aria-label={playing ? "暂停" : "播放"}
                  className="w-7 h-7 rounded-full border flex items-center justify-center transition hover:scale-105 cursor-pointer"
                  style={{
                    borderColor: "var(--ink-line)",
                    background: "var(--surface)",
                    color: "var(--text-main)",
                  }}
                >
                  {playing ? (
                    <Pause className="w-3.5 h-3.5 fill-current" />
                  ) : (
                    <Play className="w-3.5 h-3.5 fill-current ml-0.5" />
                  )}
                </motion.button>

                <motion.button
                  type="button"
                  whileTap={{ scale: 0.88 }}
                  onClick={handleNext}
                  title="下一首 (N)"
                  aria-label="下一首"
                  className="w-7 h-7 rounded-full flex items-center justify-center opacity-80 hover:opacity-100 transition cursor-pointer"
                >
                  <SkipForward className="w-3.5 h-3.5 fill-current" />
                </motion.button>
              </div>

              <div className="flex items-center gap-1 w-[56px]">
                <input
                  type="range"
                  min={0}
                  max={100}
                  value={muted ? 0 : volume}
                  aria-label="音量"
                  onChange={(e) => {
                    setMuted(false);
                    setVolume(Number(e.target.value));
                  }}
                  onDoubleClick={() => setMuted((m) => !m)}
                  className="mini-slider w-full"
                  style={{ "--prog": `${muted ? 0 : volume}%` } as React.CSSProperties}
                />
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Expandable M2 Drawer (360x448 total, borderless 3-tab surface) */}
      <AnimatePresence>
        {settingsOpen && (
          <motion.div
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.16 }}
            className="relative z-10 h-[262px] shrink-0 px-[20px] pt-[6px] pb-[14px] flex flex-col justify-between text-xs"
          >
            {/* Borderless Text Tabs: 调参 | 脸谱 | 账号 */}
            <div
              className="flex items-center justify-between pb-1.5 border-b"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              <div className="flex items-center gap-3.5">
                {(
                  [
                    ["tune", "调参"],
                    ["face", "脸谱"],
                    ["account", "账号"],
                  ] as const
                ).map(([tabKey, label]) => (
                  <button
                    key={tabKey}
                    type="button"
                    onClick={() => {
                      setDrawerTab(tabKey);
                      if (tabKey === "face") refreshProfile();
                    }}
                    className={`cursor-pointer transition ${
                      drawerTab === tabKey ? "font-bold" : "opacity-60 hover:opacity-100"
                    }`}
                    style={drawerTab === tabKey ? { color: "var(--active-tab)" } : undefined}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <span className="text-[11px]" style={{ color: "var(--text-muted)" }}>
                {drawerHint}
              </span>
            </div>

            {/* Tab 1: 调参 */}
            {drawerTab === "tune" && (
              <div className="flex-1 flex flex-col justify-evenly py-1">
                <div className="flex items-center gap-1.5">
                  {(Object.keys(PRESETS) as Array<Exclude<PresetKey, "custom">>).map((key) => {
                    const active = preset === key;
                    return (
                      <button
                        key={key}
                        type="button"
                        onClick={() => applyPreset(key)}
                        className={`flex-1 py-1 rounded-full border text-xs cursor-pointer transition ${
                          active ? "font-semibold" : "opacity-80 hover:opacity-100"
                        }`}
                        style={{
                          background: active ? "var(--pin-bg)" : "var(--surface)",
                          borderColor: active ? "var(--ink-line)" : "var(--border-subtle)",
                        }}
                      >
                        {PRESETS[key].label}
                      </button>
                    );
                  })}
                </div>

                {[
                  {
                    label: "新歌探索度",
                    value: Math.round(exploreRate * 100),
                    onChange: (pct: number) => {
                      setPreset("custom");
                      setExploreRate(pct / 100);
                    },
                    onCommit: (pct: number) =>
                      saveRecommendSettings({ preset: "custom", explore_rate: pct / 100 }, true),
                  },
                  {
                    label: "歌手 ↔ 曲风",
                    value: Math.round(artistTagBalance * 100),
                    onChange: (pct: number) => {
                      setPreset("custom");
                      setArtistTagBalance(pct / 100);
                    },
                    onCommit: (pct: number) =>
                      saveRecommendSettings(
                        { preset: "custom", artist_tag_balance: pct / 100 },
                        true
                      ),
                  },
                  {
                    label: "大众 ↔ 小众",
                    value: Math.round(nicheBias * 100),
                    onChange: (pct: number) => {
                      setPreset("custom");
                      setNicheBias(pct / 100);
                    },
                    onCommit: (pct: number) =>
                      saveRecommendSettings({ preset: "custom", niche_bias: pct / 100 }, true),
                  },
                  {
                    label: "云端日推/FM",
                    value: Math.round(cloudPoolRatio * 100),
                    onChange: (pct: number) => {
                      setPreset("custom");
                      setCloudPoolRatio(pct / 100);
                    },
                    onCommit: (pct: number) =>
                      saveRecommendSettings(
                        { preset: "custom", cloud_pool_ratio: pct / 100 },
                        true
                      ),
                  },
                ].map((slider) => (
                  <div key={slider.label} className="flex items-center gap-2.5">
                    <span className="w-[74px] shrink-0 text-xs" style={{ color: "var(--text-muted)" }}>
                      {slider.label}
                    </span>
                    <input
                      type="range"
                      min={0}
                      max={100}
                      step={5}
                      value={slider.value}
                      aria-label={slider.label}
                      onChange={(e) => slider.onChange(Number(e.target.value))}
                      onMouseUp={(e) =>
                        slider.onCommit(Number((e.target as HTMLInputElement).value))
                      }
                      onTouchEnd={(e) =>
                        slider.onCommit(Number((e.target as HTMLInputElement).value))
                      }
                      className="mini-slider flex-1"
                      style={{ "--prog": `${slider.value}%` } as React.CSSProperties}
                    />
                    <span className="w-8 text-right font-mono tabular-nums text-xs">
                      {slider.value}%
                    </span>
                  </div>
                ))}
              </div>
            )}

            {/* Tab 2: 脸谱 */}
            {drawerTab === "face" && (
              <div className="flex-1 flex items-center gap-2.5 py-1 min-h-0">
                <PersonaRadar tags={topTags} overrides={overrides} theme={theme} />
                <div className="flex-1 min-w-0 space-y-2 overflow-y-auto max-h-[195px] pr-0.5">
                  <p className="text-xs leading-snug line-clamp-3" style={{ color: "var(--text-muted)" }}>
                    {profile?.total_collected
                      ? `口味 ${profile.popularity_pref.label}，轻点胶囊可置顶强化或屏蔽：`
                      : "同步曲库后自动生成你的听歌脸谱"}
                  </p>
                  <div className="flex flex-wrap gap-1">
                    {faceChips.slice(0, 8).map((chip) => {
                      const isPin =
                        chip.kind === "tag"
                          ? overrides.pin_tags.includes(chip.value)
                          : overrides.pin_artists.includes(chip.value);
                      const isBan =
                        chip.kind === "tag"
                          ? overrides.ban_tags.includes(chip.value)
                          : overrides.ban_artists.includes(chip.value);
                      return (
                        <button
                          key={`${chip.kind}-${chip.value}`}
                          type="button"
                          onClick={() => handleGeneOverride(chip.kind, chip.value)}
                          title="点击切换：正常 → 置顶强化 → 屏蔽降权"
                          className={`px-2 py-0.5 rounded-sm border text-xs cursor-pointer transition ${
                            isPin
                              ? "font-semibold"
                              : isBan
                                ? "opacity-45 line-through"
                                : "hover:opacity-100"
                          }`}
                          style={{
                            background: isPin ? "var(--pin-bg)" : "var(--surface)",
                            borderColor: isPin ? "var(--ink-line)" : "var(--border-subtle)",
                          }}
                        >
                          {chip.value}
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}

            {/* Tab 3: 账号 */}
            {drawerTab === "account" && (
              <div className="flex-1 flex flex-col justify-evenly py-1 min-h-0">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span
                      className={`w-2 h-2 rounded-full shrink-0 ${
                        isCookieSync
                          ? "bg-emerald-500"
                          : ncmStatus?.logged_in
                            ? "bg-amber-400"
                            : "bg-zinc-400"
                      }`}
                    />
                    <span className="truncate font-medium">
                      {ncmStatus?.logged_in
                        ? `${ncmStatus.nickname || "已绑定"} · ${
                            isCookieSync ? "双向同步" : "UID 只读"
                          }`
                        : "未绑定网易云账号"}
                    </span>
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
                      className="px-2 py-1 rounded-full border flex items-center gap-1 text-[11px] cursor-pointer"
                      style={{ background: "var(--surface)", borderColor: "var(--border-subtle)" }}
                    >
                      {theme === "dark" ? <Sun className="w-3 h-3" /> : <Moon className="w-3 h-3" />}
                      <span>{theme === "dark" ? "日间" : "夜间"}</span>
                    </button>
                    <button
                      type="button"
                      onClick={handleSyncLibrary}
                      disabled={syncing}
                      className="px-2.5 py-1 rounded-full border font-medium flex items-center gap-1 text-[11px] cursor-pointer disabled:opacity-50"
                      style={{ background: "var(--pin-bg)", borderColor: "var(--ink-line)" }}
                    >
                      <RefreshCw className={`w-3 h-3 ${syncing ? "animate-spin" : ""}`} />
                      <span>同步</span>
                    </button>
                  </div>
                </div>

                <div className="flex gap-1.5">
                  {(
                    [
                      ["ncm", "网易云"],
                      ["local_dir", "本地目录"],
                      ["mock", "模拟"],
                    ] as const
                  ).map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => saveRecommendSettings({ mode: k })}
                      className={`px-2.5 py-1 rounded-full border text-[11px] cursor-pointer transition ${
                        dataSourceMode === k ? "font-semibold" : "opacity-75"
                      }`}
                      style={{
                        background: dataSourceMode === k ? "var(--pin-bg)" : "var(--surface)",
                        borderColor:
                          dataSourceMode === k ? "var(--ink-line)" : "var(--border-subtle)",
                      }}
                    >
                      {label}
                    </button>
                  ))}
                </div>

                {dataSourceMode === "ncm" && (
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-2 text-[11px]">
                      <button
                        type="button"
                        onClick={() => setAuthTab("cookie")}
                        className={`cursor-pointer ${
                          authTab === "cookie" ? "font-semibold" : "opacity-60"
                        }`}
                        style={authTab === "cookie" ? { color: "var(--active-tab)" } : undefined}
                      >
                        Cookie（红心/拉黑同步）
                      </button>
                      <span className="opacity-30">|</span>
                      <button
                        type="button"
                        onClick={() => setAuthTab("uid")}
                        className={`cursor-pointer ${
                          authTab === "uid" ? "font-semibold" : "opacity-60"
                        }`}
                        style={authTab === "uid" ? { color: "var(--active-tab)" } : undefined}
                      >
                        主页链接 / UID
                      </button>
                    </div>
                    <div className="flex gap-1.5">
                      <input
                        type="text"
                        value={authInput}
                        onChange={(e) => setAuthInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") handleBindAccount();
                        }}
                        placeholder={
                          authTab === "cookie"
                            ? "粘贴 MUSIC_U 或完整 Cookie"
                            : "粘贴网易云主页链接或数字 UID"
                        }
                        className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg border text-[11px] outline-none"
                        style={{
                          background: "var(--surface)",
                          borderColor: "var(--border-subtle)",
                          color: "var(--text-main)",
                        }}
                      />
                      <button
                        type="button"
                        onClick={handleBindAccount}
                        disabled={syncing}
                        className="px-2.5 py-1.5 rounded-lg border text-[11px] font-medium shrink-0 cursor-pointer disabled:opacity-50"
                        style={{ background: "var(--pin-bg)", borderColor: "var(--ink-line)" }}
                      >
                        绑定
                      </button>
                    </div>
                  </div>
                )}

                {dataSourceMode === "local_dir" && (
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={localDir}
                      onChange={(e) => setLocalDir(e.target.value)}
                      placeholder="例如 C:\CloudMusic"
                      className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg border text-[11px] outline-none"
                      style={{
                        background: "var(--surface)",
                        borderColor: "var(--border-subtle)",
                        color: "var(--text-main)",
                      }}
                    />
                    <button
                      type="button"
                      onClick={() =>
                        saveRecommendSettings({ mode: "local_dir" }).then(handleSyncLibrary)
                      }
                      disabled={syncing}
                      className="px-2.5 py-1.5 rounded-lg border text-[11px] font-medium shrink-0 cursor-pointer"
                      style={{ background: "var(--pin-bg)", borderColor: "var(--ink-line)" }}
                    >
                      扫描
                    </button>
                  </div>
                )}

                {dataSourceMode === "mock" && (
                  <p className="text-[11px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
                    当前处于离线模拟曲库模式，点击上方「同步」可重新生成模拟收藏与候选池。
                  </p>
                )}
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Compact Toast */}
      <AnimatePresence>
        {toast && (
          <motion.div
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 4 }}
            transition={{ duration: 0.16 }}
            className="pointer-events-none fixed bottom-2 left-1/2 -translate-x-1/2 px-3 py-1 rounded-full backdrop-blur-md border text-[11px] whitespace-nowrap shadow-lg z-50"
            style={{
              background: theme === "dark" ? "rgba(21,22,31,0.9)" : "rgba(63,52,55,0.88)",
              borderColor: "var(--border-subtle)",
              color: "#fffdf8",
            }}
          >
            {toast}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
