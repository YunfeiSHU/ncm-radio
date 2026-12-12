export type TrackMode = "discovery" | "heard";

export interface RecommendedSong {
  song_id: string;
  name: string;
  artist_names: string[];
  album_name: string;
  duration_ms: number;
  source: string;
  local_path: string | null;
  cover_url: string;
  is_favorite: boolean;
  track_type: "collected" | "discovery";
}

export interface StatusInfo {
  mode: "ncm" | "local_dir" | "mock";
  library_count: number;
  favorite_count: number;
  candidate_count: number;
  ncm_logged_in: boolean;
  local_music_dir: string;
}

export interface NcmAccountStatus {
  logged_in: boolean;
  auth_mode?: "cookie" | "uid" | "";
  nickname?: string;
  user_id?: string | null;
  message?: string;
}

export type PresetKey = "comfort" | "balanced" | "dig" | "retro" | "custom";

export interface SettingsInfo {
  mode: "ncm" | "local_dir" | "mock";
  local_music_dir: string;
  explore_rate: number;
  preset?: PresetKey;
  artist_tag_balance?: number;
  niche_bias?: number | null;
  cloud_pool_ratio?: number;
}

export interface ProfileOverrides {
  pin_tags: string[];
  ban_tags: string[];
  pin_artists: string[];
  ban_artists: string[];
}

export interface ProfileSummary {
  top_artists: Array<{ name: string; artist_id: string; weight: number }>;
  top_tags: Array<{ tag: string; weight: number }>;
  decade_weights: Record<string, number>;
  popularity_pref: {
    mean: number;
    std: number;
    niche_index: number;
    label: string;
  };
  total_collected: number;
  total_playlists: number;
  total_plays: number;
  summary_text: string;
  overrides: ProfileOverrides;
}

export interface FeedbackResponse {
  ok: boolean;
  song_id: string;
  action: string;
  message: string;
  ncm_synced: boolean;
  ncm_message: string;
}

export interface DesktopBridge {
  get_state: () => Promise<{ desktop?: boolean; hotkeys?: string[] }>;
  hide_window: () => Promise<void>;
  set_window_height?: (height: number) => Promise<void>;
  report_now_playing: (title: string, artist: string) => Promise<void>;
}

declare global {
  interface Window {
    pywebview?: { api?: DesktopBridge };
    ncmRadio?: {
      togglePlay: () => void;
      next: () => void;
      like: () => void;
      reload: () => void;
      openSettings: () => void;
      refreshStatus: () => void;
    };
  }
}
