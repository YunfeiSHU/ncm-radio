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

export interface SettingsInfo {
  mode: "ncm" | "local_dir" | "mock";
  local_music_dir: string;
  explore_rate: number;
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
  get_state: () => Promise<{ desktop?: boolean; on_top?: boolean; hotkeys?: string[] }>;
  toggle_on_top: () => Promise<boolean>;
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
