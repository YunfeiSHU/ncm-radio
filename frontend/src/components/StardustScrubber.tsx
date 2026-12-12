import { useEffect, useRef } from "react";
import type { AudioEnergy } from "../utils/audioAnalyser";
import type { CoverPalette } from "../utils/coverPalette";

interface StardustScrubberProps {
  progressPct: number;
  playing: boolean;
  theme: "dark" | "light";
  palette: CoverPalette;
  energyRef: React.MutableRefObject<AudioEnergy>;
  onSeekStart: (ratio: number) => void;
  onSeekMove: (ratio: number) => void;
  onSeekCommit: (ratio: number) => void;
}

interface DustParticle {
  u: number;
  yOff: number;
  r: number;
  spd: number;
  phase: number;
  alpha: number;
}

function roundRectPath(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number
) {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

export function StardustScrubber({
  progressPct,
  playing,
  theme,
  palette,
  energyRef,
  onSeekStart,
  onSeekMove,
  onSeekCommit,
}: StardustScrubberProps) {
  const hitRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const stateRef = useRef({
    progressPct,
    playing,
    theme,
    palette,
    hoverRatio: null as number | null,
    dragging: false,
  });
  stateRef.current.progressPct = progressPct;
  stateRef.current.playing = playing;
  stateRef.current.theme = theme;
  stateRef.current.palette = palette;

  const dustRef = useRef<DustParticle[]>(
    Array.from({ length: 22 }, () => ({
      u: Math.random(),
      yOff: (Math.random() - 0.5) * 12,
      r: 0.65 + Math.random() * 1.25,
      spd: 0.08 + Math.random() * 0.13,
      phase: Math.random() * Math.PI * 2,
      alpha: 0.25 + Math.random() * 0.5,
    }))
  );

  useEffect(() => {
    let rafId = 0;
    let lastTs = performance.now();
    let t = 0;
    let driftBlend = 0;

    const draw = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - lastTs) / 1000));
      lastTs = now;

      const {
        progressPct: pct,
        playing: isPlaying,
        theme: curTheme,
        palette: pal,
        hoverRatio,
        dragging,
      } = stateRef.current;

      const energy = energyRef.current;
      // Smoothly ramp particle flow speed down when paused
      const targetFlow = isPlaying ? 1 : 0;
      driftBlend += (targetFlow - driftBlend) * 0.06;
      t += dt * (0.35 + driftBlend * 1.25);

      const canvas = canvasRef.current;
      if (canvas) {
        const rect = canvas.getBoundingClientRect();
        const w = rect.width || 230;
        const h = rect.height || 26;
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const targetW = Math.round(w * dpr);
        const targetH = Math.round(h * dpr);
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW;
          canvas.height = targetH;
        }
        const ctx = canvas.getContext("2d");
        if (ctx) {
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          ctx.clearRect(0, 0, w, h);

          const dark = curTheme === "dark";
          const cy = h / 2;
          const ratio = Math.max(0, Math.min(1, pct / 100));
          const pad = 4;
          const trackW = Math.max(10, w - pad * 2);
          const headX = pad + ratio * trackW;
          const trackH = hoverRatio !== null || dragging ? 4 : 3.2;
          const [r1, g1, b1] = pal.primary;
          const [r2, g2, b2] = pal.secondary;

          // Base unplayed track
          roundRectPath(ctx, pad, cy - trackH / 2, trackW, trackH, trackH / 2);
          ctx.fillStyle = dark ? "rgba(230,216,211,0.18)" : "rgba(74,58,58,0.16)";
          ctx.fill();

          // Optional hover preview segment ahead of playhead
          if (hoverRatio !== null && hoverRatio > ratio) {
            const hoverW = (hoverRatio - ratio) * trackW;
            roundRectPath(ctx, headX, cy - trackH / 2, hoverW, trackH, trackH / 2);
            ctx.fillStyle = dark ? "rgba(230,216,211,0.24)" : "rgba(74,58,58,0.20)";
            ctx.fill();
          }

          // Played gradient track (Style C ice-blue -> coral rose, softly tinted by cover)
          const playedW = Math.max(0, headX - pad);
          if (playedW > 0.5) {
            const mixR = Math.round(137 * 0.68 + r1 * 0.32);
            const mixG = Math.round(162 * 0.68 + g1 * 0.32);
            const mixB = Math.round(200 * 0.68 + b1 * 0.32);
            const grad = ctx.createLinearGradient(pad, cy, headX, cy);
            grad.addColorStop(0, `rgba(${mixR},${mixG},${mixB},0.94)`);
            grad.addColorStop(0.55, `rgba(${Math.round((mixR + 230) / 2)},${Math.round((mixG + 152) / 2)},${Math.round((mixB + 144) / 2)},0.92)`);
            grad.addColorStop(1, "#e69890");

            ctx.save();
            roundRectPath(ctx, pad, cy - trackH / 2, playedW, trackH, trackH / 2);
            ctx.fillStyle = grad;
            ctx.fill();

            // Gentle traveling liquid sheen inside played track
            if (driftBlend > 0.04) {
              ctx.clip();
              const span = playedW + 70;
              const sheenX = pad - 35 + ((t * 34) % span);
              const sGrad = ctx.createLinearGradient(sheenX - 24, 0, sheenX + 24, 0);
              sGrad.addColorStop(0, "rgba(255,255,255,0)");
              sGrad.addColorStop(
                0.5,
                `rgba(255,255,255,${(0.22 + energy.overall * 0.22) * driftBlend})`
              );
              sGrad.addColorStop(1, "rgba(255,255,255,0)");
              ctx.fillStyle = sGrad;
              ctx.fillRect(pad, cy - trackH / 2, playedW, trackH);
            }
            ctx.restore();
          }

          // Flowing stardust particles gliding toward playhead orb
          if (playedW > 12) {
            const amp = 0.28 + energy.overall * 0.72;
            const particles = dustRef.current;
            for (let i = 0; i < particles.length; i += 1) {
              const pt = particles[i];
              if (driftBlend > 0.01) {
                pt.u += dt * pt.spd * (0.45 + energy.overall * 0.85) * driftBlend;
                if (pt.u > 1) pt.u -= 1;
              }
              const px = pad + pt.u * playedW;
              const env = Math.sin(pt.u * Math.PI);
              const py =
                cy +
                pt.yOff * amp * env +
                Math.sin(t * 1.45 + pt.phase) * 1.9 * env;
              const alpha =
                pt.alpha * env * (0.28 + 0.68 * driftBlend) * (dark ? 0.92 : 0.72);

              ctx.beginPath();
              ctx.arc(px, py, pt.r, 0, Math.PI * 2);
              if (pt.u > 0.72) {
                ctx.fillStyle = dark
                  ? `rgba(246,213,207,${alpha})`
                  : `rgba(230,152,144,${alpha * 0.92})`;
              } else {
                ctx.fillStyle = dark
                  ? `rgba(${Math.min(255, r1 + 95)},${Math.min(255, g1 + 85)},${Math.min(255, b1 + 70)},${alpha})`
                  : `rgba(137,162,200,${alpha * 0.92})`;
              }
              ctx.fill();
            }
          }

          // Hover ghost cursor
          if (hoverRatio !== null && !dragging) {
            const hx = pad + hoverRatio * trackW;
            ctx.beginPath();
            ctx.arc(hx, cy, 2.3, 0, Math.PI * 2);
            ctx.fillStyle = dark ? "rgba(230,216,211,0.45)" : "rgba(74,58,58,0.35)";
            ctx.fill();
          }

          // Ink-rimmed watercolor playhead orb
          const orbR =
            (hoverRatio !== null || dragging ? 4.4 : 3.8) +
            energy.bass * 0.45 * driftBlend;
          ctx.beginPath();
          ctx.arc(headX, cy, orbR, 0, Math.PI * 2);
          ctx.fillStyle = dark ? "#24222d" : "#fffdf9";
          ctx.shadowColor = `rgba(${r2},${g2},${b2},0.45)`;
          ctx.shadowBlur = 4 + energy.bass * 3;
          ctx.fill();
          ctx.shadowBlur = 0;
          ctx.lineWidth = 1.35;
          ctx.strokeStyle = dark ? "#e6d8d3" : "#4a3a3a";
          ctx.stroke();

          if (!dark) {
            ctx.strokeStyle = "rgba(236,65,65,0.5)";
            ctx.lineWidth = 1;
            ctx.stroke();
          }
        }
      }

      rafId = window.requestAnimationFrame(draw);
    };

    rafId = window.requestAnimationFrame(draw);
    return () => window.cancelAnimationFrame(rafId);
  }, [energyRef]);

  const ratioFromClientX = (clientX: number): number => {
    const el = hitRef.current;
    if (!el) return 0;
    const rect = el.getBoundingClientRect();
    const pad = 4;
    const usable = Math.max(1, rect.width - pad * 2);
    return Math.max(0, Math.min(1, (clientX - rect.left - pad) / usable));
  };

  return (
    <div
      ref={hitRef}
      role="slider"
      tabIndex={0}
      aria-label="播放进度"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(progressPct)}
      className="relative flex-1 h-6 flex items-center cursor-pointer outline-none focus-visible:ring-1 focus-visible:ring-rose-400/60 rounded-full"
      onPointerDown={(e) => {
        stateRef.current.dragging = true;
        e.currentTarget.setPointerCapture(e.pointerId);
        onSeekStart(ratioFromClientX(e.clientX));
      }}
      onPointerMove={(e) => {
        const r = ratioFromClientX(e.clientX);
        stateRef.current.hoverRatio = r;
        if (stateRef.current.dragging) {
          onSeekMove(r);
        }
      }}
      onPointerUp={(e) => {
        if (!stateRef.current.dragging) return;
        stateRef.current.dragging = false;
        onSeekCommit(ratioFromClientX(e.clientX));
      }}
      onPointerCancel={() => {
        stateRef.current.dragging = false;
        onSeekCommit(stateRef.current.progressPct / 100);
      }}
      onPointerLeave={() => {
        stateRef.current.hoverRatio = null;
      }}
      onKeyDown={(e) => {
        const cur = stateRef.current.progressPct / 100;
        if (e.key === "ArrowRight") {
          e.preventDefault();
          onSeekCommit(Math.min(1, cur + 0.03));
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          onSeekCommit(Math.max(0, cur - 0.03));
        }
      }}
    >
      <canvas ref={canvasRef} className="w-full h-full block pointer-events-none" />
    </div>
  );
}
