import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Heart,
  Minus,
  Moon,
  Pause,
  Pin,
  Play,
  RefreshCw,
  Settings,
  SkipForward,
  Sun,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import type {
  FeedbackResponse,
  NcmAccountStatus,
  RecommendedSong,
  SettingsInfo,
  StatusInfo,
  TrackMode,
} from "./types";

const COMPACT_HEIGHT = 176;
const SETTINGS_HEIGHT = 448;

function fmtTime(sec: number): string {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function coverFallbackGradient(seed: string): string {
  let h = 0;
  for (let i = 0; i < seed.length; i += 1) {
    h = (h * 31 + seed.charCodeAt(i)) % 360;
  }
  return `linear-gradient(135deg, hsl(${h}, 72%, 50%), hsl(${(h + 44) % 360}, 62%, 24%))`;
}

function coverUrlFor(song: RecommendedSong | null): string {
  if (!song) return "";
  if (song.song_id && /^\d+$/.test(song.song_id)) {
    return `/api/ncm/cover/${encodeURIComponent(song.song_id)}`;
  }
  return song.cover_url || "";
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

  const [theme, setTheme] = useState<"dark" | "light">(() =>
    localStorage.getItem("ncmradio_theme") === "light" ? "light" : "dark"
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

  const [glowRgb, setGlowRgb] = useState<[number, number, number]>([236, 65, 65]);
  const [coverBroken, setCoverBroken] = useState(false);
  const [toast, setToast] = useState("");

  // Desktop & Settings
  const [isDesktop, setIsDesktop] = useState(false);
  const [onTop, setOnTop] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [status, setStatus] = useState<StatusInfo | null>(null);
  const [ncmStatus, setNcmStatus] = useState<NcmAccountStatus | null>(null);
  const [exploreRate, setExploreRate] = useState(0.2);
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

  const playSongObject = useCallback(
    async (song: RecommendedSong, idx: number) => {
      const audio = audioRef.current;
      if (!audio) return;
      setIndex(idx);
      setNowSong(song);
      setCoverBroken(false);
      setCurTime(0);
      setDuration(song.duration_ms ? song.duration_ms / 1000 : 0);

      const streamUrl =
        song.local_path || song.source === "local_file"
          ? `/api/local/audio/${encodeURIComponent(song.song_id)}`
          : `/api/ncm/stream/${encodeURIComponent(song.song_id)}`;
      audio.src = streamUrl;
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
  }, [sendFeedback, showToast]);

  const handleDislike = useCallback(async () => {
    const cur = stateRef.current.nowSong;
    if (!cur) return;
    const res = await sendFeedback(cur, "dislike");
    showToast(res?.ncm_synced ? "已拉黑并同步网易云" : "已永久拉黑，切下一首");
    const { queue: q, index: idx, mode: m } = stateRef.current;
    const nextQueue = q.filter((s) => s.song_id !== cur.song_id);
    setQueue(nextQueue);
    if (nextQueue.length === 0) {
      await loadQueue(m, { autoPlay: true });
    } else {
      const nextIdx = idx >= 0 ? Math.min(idx, nextQueue.length - 1) : 0;
      await playSongObject(nextQueue[nextIdx], nextIdx);
    }
  }, [loadQueue, playSongObject, sendFeedback, showToast]);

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
      const [st, ncm, cfg] = await Promise.all([
        apiFetch<StatusInfo>("/api/status"),
        apiFetch<NcmAccountStatus>("/api/ncm/status").catch(() => null),
        apiFetch<SettingsInfo>("/api/settings").catch(() => null),
      ]);
      setStatus(st);
      setNcmStatus(ncm);
      if (cfg) {
        setExploreRate(cfg.explore_rate ?? 0.2);
        setDataSourceMode(cfg.mode ?? "ncm");
        setLocalDir(cfg.local_music_dir ?? "");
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
    const initBridge = async () => {
      const api = desktopApi();
      if (!api) return;
      setIsDesktop(true);
      try {
        const st = await api.get_state();
        setOnTop(Boolean(st?.on_top));
      } catch {
        // ignore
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
      } else if (e.code === "ArrowRight" && audioRef.current?.src && Number.isFinite(audioRef.current.duration)) {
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

  // Extract ambient color from cover art
  const handleCoverLoad = (img: HTMLImageElement) => {
    try {
      const canvas = document.createElement("canvas");
      canvas.width = 16;
      canvas.height = 16;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(img, 0, 0, 16, 16);
      const data = ctx.getImageData(0, 0, 16, 16).data;
      let r = 0;
      let g = 0;
      let b = 0;
      let count = 0;
      for (let i = 0; i < data.length; i += 4) {
        const lum = data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114;
        if (lum > 30 && lum < 230) {
          r += data[i];
          g += data[i + 1];
          b += data[i + 2];
          count += 1;
        }
      }
      if (count > 0) {
        setGlowRgb([Math.round(r / count), Math.round(g / count), Math.round(b / count)]);
      }
    } catch {
      // ignore canvas errors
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

  const handleSaveSettings = async (nextMode: "ncm" | "local_dir" | "mock", nextRate: number) => {
    setDataSourceMode(nextMode);
    setExploreRate(nextRate);
    try {
      await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          mode: nextMode,
          explore_rate: nextRate,
          local_music_dir: localDir.trim(),
        }),
      });
      await refreshStatus();
    } catch {
      // ignore
    }
  };

  const srcCover = coverUrlFor(nowSong);
  const progressPct = duration > 0 ? Math.min(100, Math.max(0, (curTime / duration) * 100)) : 0;
  const artistsText = nowSong?.artist_names?.join(" / ") || (status?.library_count === 0 ? "点击右上角 ⚙ 绑定网易云" : "点击播放开始听歌");
  const isCookieSync = ncmStatus?.logged_in && ncmStatus.auth_mode === "cookie";

  return (
    <div
      className="relative w-full h-full flex flex-col overflow-hidden"
      style={{
        background:
          theme === "dark"
            ? `radial-gradient(circle at 18% 24%, rgba(${glowRgb[0]}, ${glowRgb[1]}, ${glowRgb[2]}, 0.34), transparent 62%), radial-gradient(circle at 88% 85%, rgba(79, 70, 229, 0.2), transparent 55%), #12131a`
            : `radial-gradient(circle at 18% 24%, rgba(${glowRgb[0]}, ${glowRgb[1]}, ${glowRgb[2]}, 0.16), transparent 62%), #f6f7fb`,
      }}
    >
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
        onEnded={() => playNext()}
        onError={() => {
          if (!stateRef.current.nowSong) return;
          setPlaying(false);
          failStreakRef.current += 1;
          if (failStreakRef.current <= 3) {
            showToast(`《${stateRef.current.nowSong.name}》受限，自动切下一首`);
            window.setTimeout(() => playNext(), 500);
          } else {
            showToast("连续多首无法播放，请检查网络");
          }
        }}
      />

      {/* Main 360x176 Player Area */}
      <div className="h-[176px] shrink-0 px-3.5 py-3 flex flex-col justify-between">
        {/* Top Row: Cover + Title (Drag Region) + Controls */}
        <div className="flex items-center gap-3">
          {/* Draggable Album Cover */}
          <div
            className="pywebview-drag-region w-14 h-14 rounded-[14px] shrink-0 overflow-hidden shadow-lg relative flex items-center justify-center border"
            style={{
              borderColor: "var(--border-subtle)",
              background: coverFallbackGradient(nowSong?.name || "NCM"),
            }}
          >
            <AnimatePresence mode="wait">
              {srcCover && !coverBroken ? (
                <motion.img
                  key={srcCover}
                  src={srcCover}
                  alt=""
                  initial={{ opacity: 0, scale: 0.94 }}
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
          </div>

          {/* Title / Artist + Right Controls */}
          <div className="min-w-0 flex-1 flex flex-col justify-center gap-0.5">
            <div className="flex items-center justify-between gap-1.5">
              {/* Draggable Song Title */}
              <div className="pywebview-drag-region min-w-0 flex-1 pr-1 cursor-move">
                <h1 className="text-[14px] font-semibold leading-tight truncate">
                  {nowSong ? nowSong.name : "网易云随心听"}
                </h1>
              </div>

              {/* Non-draggable Action Cluster */}
              <div className="flex items-center gap-0.5 shrink-0">
                <button
                  onClick={handleSwitchMode}
                  title="切换推荐模式（不打断当前播放）"
                  className="px-2 py-0.5 rounded-full text-[11px] font-medium transition active:scale-95 border"
                  style={{
                    background: "var(--surface)",
                    borderColor: "var(--border-subtle)",
                    color: "var(--text-main)",
                  }}
                >
                  {mode === "discovery" ? "新歌" : "听过"}
                </button>
                {isDesktop && (
                  <button
                    onClick={async () => {
                      const next = await desktopApi()?.toggle_on_top();
                      setOnTop(Boolean(next));
                      showToast(next ? "窗口已置顶" : "已取消置顶");
                    }}
                    title="窗口置顶"
                    className={`w-6 h-6 rounded-full flex items-center justify-center transition ${
                      onTop ? "text-rose-400" : "opacity-60 hover:opacity-100"
                    }`}
                  >
                    <Pin className="w-3.5 h-3.5" />
                  </button>
                )}
                <button
                  onClick={() => toggleSettings()}
                  title="设置与账号同步"
                  className={`w-6 h-6 rounded-full flex items-center justify-center transition ${
                    settingsOpen ? "text-rose-400 rotate-45" : "opacity-60 hover:opacity-100"
                  }`}
                >
                  <Settings className="w-3.5 h-3.5" />
                </button>
                {isDesktop && (
                  <button
                    onClick={() => desktopApi()?.hide_window()}
                    title="最小化到托盘 (Ctrl+Alt+M 呼出)"
                    className="w-6 h-6 rounded-full flex items-center justify-center opacity-60 hover:opacity-100 transition"
                  >
                    <Minus className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            </div>

            {/* Draggable Artist Subtitle */}
            <div className="pywebview-drag-region min-w-0 cursor-move">
              <p className="text-[12px] truncate" style={{ color: "var(--text-muted)" }}>
                {artistsText}
              </p>
            </div>
          </div>
        </div>

        {/* Middle Row: Sleek Progress Bar */}
        <div className="flex items-center gap-2 px-0.5">
          <span
            className="text-[11px] font-mono tabular-nums w-8 shrink-0"
            style={{ color: "var(--text-muted)" }}
          >
            {fmtTime(curTime)}
          </span>
          <input
            type="range"
            min={0}
            max={1000}
            value={Math.round(progressPct * 10)}
            aria-label="播放进度"
            onChange={(e) => {
              setSeeking(true);
              const ratio = Number(e.target.value) / 1000;
              if (duration > 0) setCurTime(ratio * duration);
            }}
            onMouseUp={(e) => {
              const audio = audioRef.current;
              const val = Number((e.target as HTMLInputElement).value);
              if (audio && Number.isFinite(audio.duration) && audio.duration > 0) {
                audio.currentTime = (val / 1000) * audio.duration;
              }
              setSeeking(false);
            }}
            onTouchEnd={(e) => {
              const audio = audioRef.current;
              const val = Number((e.target as HTMLInputElement).value);
              if (audio && Number.isFinite(audio.duration) && audio.duration > 0) {
                audio.currentTime = (val / 1000) * audio.duration;
              }
              setSeeking(false);
            }}
            className="mini-slider flex-1"
            style={{ "--prog": `${progressPct.toFixed(2)}%` } as React.CSSProperties}
          />
          <span
            className="text-[11px] font-mono tabular-nums w-8 shrink-0 text-right"
            style={{ color: "var(--text-muted)" }}
          >
            {fmtTime(duration)}
          </span>
        </div>

        {/* Bottom Row: Core 4 Controls + Volume */}
        <div className="flex items-center justify-between">
          <button
            onClick={handleDislike}
            title="不喜欢（本地拉黑并同步网易云不再推荐）"
            className="w-8 h-8 rounded-full flex items-center justify-center opacity-65 hover:opacity-100 hover:bg-white/10 transition active:scale-90"
          >
            <X className="w-4 h-4" />
          </button>

          <div className="flex items-center gap-3.5">
            <motion.button
              whileTap={{ scale: 0.85 }}
              onClick={handleLikeToggle}
              title={nowSong?.is_favorite ? "取消红心（同步网易云）" : "喜欢红心（同步网易云）"}
              className="w-8 h-8 rounded-full flex items-center justify-center transition"
            >
              <Heart
                className={`w-[18px] h-[18px] transition-colors ${
                  nowSong?.is_favorite
                    ? "fill-[#ec4141] text-[#ec4141]"
                    : "opacity-70 hover:opacity-100"
                }`}
              />
            </motion.button>

            <motion.button
              whileTap={{ scale: 0.92 }}
              onClick={handleTogglePlay}
              title={playing ? "暂停 (Space)" : "播放 (Space)"}
              className="w-9 h-9 rounded-full bg-gradient-to-br from-[#ff5757] to-[#d42525] text-white shadow-md shadow-rose-600/35 flex items-center justify-center hover:brightness-110 transition"
            >
              {playing ? (
                <Pause className="w-4 h-4 fill-current" />
              ) : (
                <Play className="w-4 h-4 fill-current ml-0.5" />
              )}
            </motion.button>

            <motion.button
              whileTap={{ scale: 0.88 }}
              onClick={handleNext}
              title="下一首 (N)"
              className="w-8 h-8 rounded-full flex items-center justify-center opacity-75 hover:opacity-100 hover:bg-white/10 transition"
            >
              <SkipForward className="w-4 h-4 fill-current" />
            </motion.button>
          </div>

          <div className="flex items-center gap-1.5 w-[72px]">
            <button
              onClick={() => setMuted((m) => !m)}
              title="静音 / 恢复"
              className="opacity-65 hover:opacity-100 transition shrink-0"
            >
              {muted || volume === 0 ? (
                <VolumeX className="w-3.5 h-3.5" />
              ) : (
                <Volume2 className="w-3.5 h-3.5" />
              )}
            </button>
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
              className="mini-slider w-full"
              style={
                {
                  "--prog": `${muted ? 0 : volume}%`,
                  "--slider-fill": theme === "dark" ? "rgba(255,255,255,0.78)" : "#52525b",
                } as React.CSSProperties
              }
            />
          </div>
        </div>
      </div>

      {/* Expandable Compact Settings Drawer */}
      <AnimatePresence>
        {settingsOpen && (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            transition={{ duration: 0.18 }}
            className="flex-1 overflow-y-auto px-3.5 pb-3 pt-2 border-t text-xs space-y-2.5"
            style={{ borderColor: "var(--border-subtle)" }}
          >
            {/* Account Status & Sync */}
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 min-w-0">
                <span
                  className={`w-2 h-2 rounded-full shrink-0 ${
                    isCookieSync
                      ? "bg-emerald-400"
                      : ncmStatus?.logged_in
                        ? "bg-amber-400"
                        : "bg-zinc-400"
                  }`}
                />
                <span className="truncate font-medium">
                  {ncmStatus?.logged_in
                    ? `${ncmStatus.nickname || "已绑定"} · ${
                        isCookieSync ? "支持双向同步" : "UID 只读"
                      }`
                    : "未绑定网易云账号"}
                </span>
              </div>
              <span className="shrink-0" style={{ color: "var(--text-muted)" }}>
                库 {status?.library_count ?? 0} · 新歌 {status?.candidate_count ?? 0}
              </span>
            </div>

            {/* Data Source Selector */}
            <div className="flex items-center justify-between gap-2">
              <div className="flex gap-1">
                {(
                  [
                    ["ncm", "网易云"],
                    ["local_dir", "本地目录"],
                    ["mock", "模拟"],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    onClick={() => handleSaveSettings(k, exploreRate)}
                    className={`px-2 py-1 rounded-md border text-[11px] transition ${
                      dataSourceMode === k ? "font-semibold border-rose-500/60 text-rose-400" : ""
                    }`}
                    style={{
                      background: "var(--surface)",
                      borderColor:
                        dataSourceMode === k ? "rgba(236,65,65,0.55)" : "var(--border-subtle)",
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
                  className="px-2 py-1 rounded-md border flex items-center gap-1 text-[11px]"
                  style={{ background: "var(--surface)", borderColor: "var(--border-subtle)" }}
                >
                  {theme === "dark" ? <Sun className="w-3 h-3" /> : <Moon className="w-3 h-3" />}
                  <span>{theme === "dark" ? "浅色" : "深色"}</span>
                </button>
                <button
                  onClick={handleSyncLibrary}
                  disabled={syncing}
                  className="px-2.5 py-1 rounded-md bg-rose-500 text-white font-medium flex items-center gap-1 text-[11px] disabled:opacity-50"
                >
                  <RefreshCw className={`w-3 h-3 ${syncing ? "animate-spin" : ""}`} />
                  <span>同步</span>
                </button>
              </div>
            </div>

            {/* Cookie / UID Binding Input */}
            {dataSourceMode === "ncm" && (
              <div className="space-y-1.5">
                <div className="flex items-center gap-2 text-[11px]">
                  <button
                    onClick={() => setAuthTab("cookie")}
                    className={authTab === "cookie" ? "text-rose-400 font-semibold" : "opacity-60"}
                  >
                    Cookie（支持红心/拉黑同步）
                  </button>
                  <span className="opacity-30">|</span>
                  <button
                    onClick={() => setAuthTab("uid")}
                    className={authTab === "uid" ? "text-rose-400 font-semibold" : "opacity-60"}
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
                    onClick={handleBindAccount}
                    disabled={syncing}
                    className="px-2.5 py-1.5 rounded-lg bg-rose-500 text-white text-[11px] font-medium shrink-0 disabled:opacity-50"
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
                  onClick={() => handleSaveSettings("local_dir", exploreRate).then(handleSyncLibrary)}
                  disabled={syncing}
                  className="px-2.5 py-1.5 rounded-lg bg-rose-500 text-white text-[11px] font-medium shrink-0"
                >
                  扫描
                </button>
              </div>
            )}

            {/* Explore Rate Slider */}
            <div className="flex items-center gap-2.5 pt-0.5">
              <span className="text-[11px] shrink-0" style={{ color: "var(--text-muted)" }}>
                新歌探索度
              </span>
              <input
                type="range"
                min={0}
                max={100}
                step={5}
                value={Math.round(exploreRate * 100)}
                onChange={(e) => setExploreRate(Number(e.target.value) / 100)}
                onMouseUp={() => handleSaveSettings(dataSourceMode, exploreRate)}
                className="mini-slider flex-1"
                style={{ "--prog": `${Math.round(exploreRate * 100)}%` } as React.CSSProperties}
              />
              <span className="text-[11px] font-mono w-8 text-right">
                {Math.round(exploreRate * 100)}%
              </span>
            </div>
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
            className="pointer-events-none fixed bottom-2 left-1/2 -translate-x-1/2 px-3 py-1 rounded-full bg-black/80 backdrop-blur-md border border-white/15 text-[11px] text-white whitespace-nowrap shadow-lg z-50"
          >
            {toast}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
