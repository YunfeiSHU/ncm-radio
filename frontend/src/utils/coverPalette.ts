export type RgbTuple = [number, number, number];

export interface CoverPalette {
  primary: RgbTuple;
  secondary: RgbTuple;
}

const DEFAULT_PALETTE: CoverPalette = {
  primary: [82, 168, 232],
  secondary: [139, 92, 246],
};

function hslToRgb(h: number, s: number, l: number): RgbTuple {
  const c = (1 - Math.abs(2 * l - 1)) * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = l - c / 2;
  let r = 0;
  let g = 0;
  let b = 0;
  if (h < 60) {
    r = c;
    g = x;
  } else if (h < 120) {
    r = x;
    g = c;
  } else if (h < 180) {
    g = c;
    b = x;
  } else if (h < 240) {
    g = x;
    b = c;
  } else if (h < 300) {
    r = x;
    b = c;
  } else {
    r = c;
    b = x;
  }
  return [
    Math.round((r + m) * 255),
    Math.round((g + m) * 255),
    Math.round((b + m) * 255),
  ];
}

function rgbToHue([r, g, b]: RgbTuple): number {
  const rn = r / 255;
  const gn = g / 255;
  const bn = b / 255;
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const d = max - min;
  if (d === 0) return 0;
  let h = 0;
  if (max === rn) h = ((gn - bn) / d) % 6;
  else if (max === gn) h = (bn - rn) / d + 2;
  else h = (rn - gn) / d + 4;
  return (h * 60 + 360) % 360;
}

function shiftHue([r, g, b]: RgbTuple, deg: number): RgbTuple {
  const rn = r / 255;
  const gn = g / 255;
  const bn = b / 255;
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const l = (max + min) / 2;
  const d = max - min;
  const s = d === 0 ? 0.45 : d / (1 - Math.abs(2 * l - 1));
  const h = (rgbToHue([r, g, b]) + deg + 360) % 360;
  return hslToRgb(h, Math.min(0.85, Math.max(0.45, s)), Math.min(0.68, Math.max(0.46, l)));
}

export function fallbackPaletteFor(seed: string): CoverPalette {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash * 31 + seed.charCodeAt(i)) % 360;
  }
  return {
    primary: hslToRgb(hash, 0.72, 0.56),
    secondary: hslToRgb((hash + 48) % 360, 0.68, 0.54),
  };
}

/**
 * Extracts a harmonious primary + secondary color pair from an album cover image
 * for the aurora background and stardust progress gradient.
 */
export function extractCoverPalette(img: HTMLImageElement): CoverPalette | null {
  try {
    const canvas = document.createElement("canvas");
    canvas.width = 16;
    canvas.height = 16;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.drawImage(img, 0, 0, 16, 16);
    const data = ctx.getImageData(0, 0, 16, 16).data;

    const samples: Array<{ rgb: RgbTuple; sat: number; hue: number }> = [];
    for (let i = 0; i < data.length; i += 4) {
      const r = data[i];
      const g = data[i + 1];
      const b = data[i + 2];
      const lum = r * 0.299 + g * 0.587 + b * 0.114;
      if (lum <= 28 || lum >= 235) continue;
      const sat = Math.max(r, g, b) - Math.min(r, g, b);
      samples.push({
        rgb: [r, g, b],
        sat,
        hue: rgbToHue([r, g, b]),
      });
    }

    if (samples.length === 0) return DEFAULT_PALETTE;

    // Prefer saturated samples if enough exist so neutral clouds don't wash out accent colors
    const vivid = samples.filter((s) => s.sat > 22);
    const pool = vivid.length >= 12 ? vivid : samples;

    let sumR = 0;
    let sumG = 0;
    let sumB = 0;
    let weightSum = 0;
    for (const s of pool) {
      const w = 1 + s.sat / 64;
      sumR += s.rgb[0] * w;
      sumG += s.rgb[1] * w;
      sumB += s.rgb[2] * w;
      weightSum += w;
    }

    const primary: RgbTuple = [
      Math.round(sumR / weightSum),
      Math.round(sumG / weightSum),
      Math.round(sumB / weightSum),
    ];
    const primaryHue = rgbToHue(primary);

    // Find a secondary cluster with hue separation >= 28 deg
    const distant = pool.filter((s) => {
      const diff = Math.abs(s.hue - primaryHue);
      const wrapDiff = Math.min(diff, 360 - diff);
      return wrapDiff >= 28;
    });

    let secondary: RgbTuple;
    if (distant.length >= 6) {
      let sr = 0;
      let sg = 0;
      let sb = 0;
      let sw = 0;
      for (const s of distant) {
        const w = 1 + s.sat / 64;
        sr += s.rgb[0] * w;
        sg += s.rgb[1] * w;
        sb += s.rgb[2] * w;
        sw += w;
      }
      secondary = [Math.round(sr / sw), Math.round(sg / sw), Math.round(sb / sw)];
    } else {
      secondary = shiftHue(primary, 42);
    }

    return { primary, secondary };
  } catch {
    return null;
  }
}
