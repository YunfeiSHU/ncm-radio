export interface AudioEnergy {
  bass: number;
  mid: number;
  treble: number;
  overall: number;
  hasLiveSignal: boolean;
}

interface AnalyserBinding {
  ctx: AudioContext;
  analyser: AnalyserNode;
  bins: Uint8Array<ArrayBuffer>;
}

const elementBindings = new WeakMap<HTMLAudioElement, AnalyserBinding>();

/**
 * Attaches (once per HTMLAudioElement) a Web Audio AnalyserNode and samples
 * smoothed bass/mid/treble energy. Gracefully falls back to a soothing
 * breathing curve whenever audio data is silent, paused, or unavailable.
 */
export class SmoothAudioTracker {
  private smoothBass = 0;
  private smoothMid = 0;
  private smoothTreble = 0;
  private smoothOverall = 0;
  private silentFrames = 0;
  private fallbackPhase = 0;

  ensureConnected(audio: HTMLAudioElement | null): AnalyserBinding | null {
    if (!audio) return null;
    const existing = elementBindings.get(audio);
    if (existing) {
      if (existing.ctx.state === "suspended") {
        existing.ctx.resume().catch(() => {});
      }
      return existing;
    }

    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return null;

    try {
      const ctx = new AudioCtx();
      const source = ctx.createMediaElementSource(audio);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 128;
      analyser.smoothingTimeConstant = 0.86;

      source.connect(analyser);
      analyser.connect(ctx.destination);

      const bins = new Uint8Array(new ArrayBuffer(analyser.frequencyBinCount));
      const binding: AnalyserBinding = { ctx, analyser, bins };
      elementBindings.set(audio, binding);
      if (ctx.state === "suspended") {
        ctx.resume().catch(() => {});
      }
      return binding;
    } catch {
      return null;
    }
  }

  sample(audio: HTMLAudioElement | null, playing: boolean, dtSec: number): AudioEnergy {
    const dt = Math.min(0.05, Math.max(0.001, dtSec));
    let targetBass = 0;
    let targetMid = 0;
    let targetTreble = 0;
    let hasLiveSignal = false;

    if (playing && audio) {
      const binding = elementBindings.get(audio);
      if (binding && binding.ctx.state === "running") {
        binding.analyser.getByteFrequencyData(binding.bins);
        const len = binding.bins.length;
        const bassEnd = Math.max(2, Math.floor(len * 0.14));
        const midEnd = Math.max(bassEnd + 2, Math.floor(len * 0.5));

        let bSum = 0;
        let mSum = 0;
        let tSum = 0;
        for (let i = 0; i < len; i += 1) {
          const v = binding.bins[i] / 255;
          if (i < bassEnd) bSum += v;
          else if (i < midEnd) mSum += v;
          else tSum += v;
        }
        const rawBass = bSum / bassEnd;
        const rawMid = mSum / Math.max(1, midEnd - bassEnd);
        const rawTreble = tSum / Math.max(1, len - midEnd);
        const rawTotal = rawBass * 0.45 + rawMid * 0.38 + rawTreble * 0.17;

        if (rawTotal > 0.015) {
          this.silentFrames = 0;
          hasLiveSignal = true;
          // Compress dynamic range slightly so motion stays calm and pleasant
          targetBass = Math.min(1, Math.pow(rawBass, 0.82) * 0.95);
          targetMid = Math.min(1, Math.pow(rawMid, 0.85) * 0.95);
          targetTreble = Math.min(1, Math.pow(rawTreble, 0.9) * 0.95);
        } else {
          this.silentFrames += 1;
        }
      } else {
        this.silentFrames += 1;
      }

      // Soothing organic breathing fallback during intro/silence or WebView restriction
      if (!hasLiveSignal && this.silentFrames > 18) {
        this.fallbackPhase += dt * 1.55;
        const waveA = 0.5 + 0.5 * Math.sin(this.fallbackPhase);
        const waveB = 0.5 + 0.5 * Math.sin(this.fallbackPhase * 0.62 + 1.2);
        targetBass = 0.24 + waveA * 0.34;
        targetMid = 0.22 + waveB * 0.32;
        targetTreble = 0.18 + 0.5 * (waveA * 0.5 + waveB * 0.5) * 0.28;
      }
    } else {
      this.silentFrames = 0;
    }

    // Silky Attack / Release exponential smoothing (never snappy/jittery)
    const smooth = (cur: number, target: number) => {
      const k = target > cur ? 0.14 : 0.05;
      return cur + (target - cur) * (1 - Math.pow(1 - k, dt * 60));
    };

    this.smoothBass = smooth(this.smoothBass, targetBass);
    this.smoothMid = smooth(this.smoothMid, targetMid);
    this.smoothTreble = smooth(this.smoothTreble, targetTreble);
    const targetOverall =
      this.smoothBass * 0.45 + this.smoothMid * 0.38 + this.smoothTreble * 0.17;
    this.smoothOverall = smooth(this.smoothOverall, targetOverall);

    return {
      bass: this.smoothBass,
      mid: this.smoothMid,
      treble: this.smoothTreble,
      overall: this.smoothOverall,
      hasLiveSignal,
    };
  }
}
