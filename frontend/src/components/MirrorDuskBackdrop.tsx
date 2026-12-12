import type { CoverPalette } from "../utils/coverPalette";

interface MirrorDuskBackdropProps {
  expanded: boolean;
  theme: "dark" | "light";
  palette: CoverPalette;
}

export function MirrorDuskBackdrop({
  expanded,
  theme,
  palette,
}: MirrorDuskBackdropProps) {
  const dark = theme === "dark";
  const height = expanded ? 448 : 176;
  const innerBottom = height - 10;

  const marginBg = dark ? "#15161f" : "#fffdf8";
  const ink = dark ? "#e6d8d3" : "#4a3a3a";
  const skyA = dark ? "#22273a" : "#dde7f7";
  const skyB = dark ? "#2a2433" : "#f6e8dc";
  const skyC = dark ? "#33252c" : "#f6d5cf";
  const sunBeam = dark ? "#2b2836" : "#fff9f0";
  const branchFill = dark ? "#685854" : "#8c7368";
  const leafRose = dark ? "#c87a74" : "#e69890";

  const [r1, g1, b1] = palette.primary;
  const [r2, g2, b2] = palette.secondary;
  const tintPrimary = `rgb(${r1}, ${g1}, ${b1})`;
  const tintSecondary = `rgb(${r2}, ${g2}, ${b2})`;

  const clipId = `c-clip-${theme}-${height}`;
  const skyId = `c-sky-${theme}`;
  const tintAId = `c-tint-a-${theme}`;
  const tintBId = `c-tint-b-${theme}`;

  return (
    <svg
      viewBox={`0 0 360 ${height}`}
      className="pointer-events-none absolute inset-0 w-full h-full block"
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={skyId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor={skyA} />
          <stop offset="52%" stopColor={skyB} />
          <stop offset="100%" stopColor={skyC} />
        </linearGradient>
        <radialGradient id={tintAId} cx="0.18" cy="0.22" r="0.58">
          <stop offset="0%" stopColor={tintPrimary} stopOpacity={dark ? 0.24 : 0.18} />
          <stop offset="100%" stopColor={tintPrimary} stopOpacity={0} />
        </radialGradient>
        <radialGradient id={tintBId} cx="0.86" cy="0.78" r="0.56">
          <stop offset="0%" stopColor={tintSecondary} stopOpacity={dark ? 0.18 : 0.14} />
          <stop offset="100%" stopColor={tintSecondary} stopOpacity={0} />
        </radialGradient>
        <clipPath id={clipId}>
          <rect x="11" y="9" width="338" height={innerBottom - 9} />
        </clipPath>
      </defs>

      <rect width="360" height={height} fill={marginBg} />

      <g clipPath={`url(#${clipId})`}>
        <rect x="11" y="9" width="338" height={innerBottom - 9} fill={`url(#${skyId})`} />
        <rect x="11" y="9" width="338" height={innerBottom - 9} fill={`url(#${tintAId})`} />
        <rect x="11" y="9" width="338" height={innerBottom - 9} fill={`url(#${tintBId})`} />

        {/* Oblique morning/dusk light beam across lower-right surface */}
        <polygon
          points={`104,${innerBottom} 349,${Math.max(46, Math.round(innerBottom * 0.42))} 349,${innerBottom}`}
          fill={sunBeam}
          opacity={dark ? 0.68 : 0.86}
        />

        {/* Swaying botanical branch across upper right */}
        <g className="twig-sway">
          <path
            d="M349,24 C308,34 252,44 190,34 C248,38 302,26 349,10 Z"
            fill={branchFill}
            stroke={ink}
            strokeWidth="1"
          />
          <path
            d="M236,36 C228,26 232,16 240,18 C242,26 239,32 236,36 Z"
            fill={leafRose}
            stroke={ink}
            strokeWidth="0.9"
          />
        </g>

        {/* Diagonal mirror reflection sheen */}
        <g className="glint-sweep">
          <polygon
            points={`222,9 268,9 ${222 - height * 0.42},${innerBottom} ${190 - height * 0.42},${innerBottom}`}
            fill="#FFFFFF"
            opacity={dark ? 0.06 : 0.32}
          />
        </g>
      </g>

      {/* Four hand-drawn corner-overshoot ink frame strokes (clean symmetrical margin) */}
      <g stroke={ink} strokeWidth="1.25" strokeLinecap="round">
        <line x1="4" y1="9.2" x2="356" y2="9" />
        <line x1="4" y1={innerBottom} x2="356" y2={innerBottom + 0.2} />
        <line x1="11.2" y1="3" x2="11" y2={innerBottom + 7} />
        <line x1="349" y1="3" x2="349.2" y2={innerBottom + 7} />
      </g>
    </svg>
  );
}
