import type { ProfileOverrides } from "../types";

interface RadarGene {
  label: string;
  weight: number;
}

interface PersonaRadarProps {
  tags: Array<{ tag: string; weight: number }>;
  overrides: ProfileOverrides;
  theme: "dark" | "light";
}

const FALLBACK_GENES: RadarGene[] = [
  { label: "曲风", weight: 0.42 },
  { label: "氛围", weight: 0.36 },
  { label: "旋律", weight: 0.4 },
  { label: "年代", weight: 0.34 },
  { label: "人声", weight: 0.38 },
  { label: "节奏", weight: 0.35 },
];

export function PersonaRadar({ tags, overrides, theme }: PersonaRadarProps) {
  const dark = theme === "dark";
  const ringColor = dark ? "rgba(230,216,211,0.22)" : "rgba(74,58,58,0.18)";
  const polyStroke = dark ? "#e69890" : "#4a3a3a";
  const polyFill = dark ? "rgba(137,162,200,0.32)" : "rgba(137,162,200,0.34)";
  const labelDefault = dark ? "#f4eeec" : "#3f3437";
  const pinColor = dark ? "#f0a89e" : "#c96f66";
  const banColor = dark ? "rgba(230,216,211,0.38)" : "rgba(125,104,105,0.45)";

  const pinSet = new Set(overrides.pin_tags);
  const banSet = new Set(overrides.ban_tags);

  const genes: RadarGene[] = [];
  for (const item of tags) {
    if (genes.length >= 6) break;
    genes.push({ label: item.tag, weight: item.weight });
  }
  while (genes.length < 6) {
    const fb = FALLBACK_GENES[genes.length];
    genes.push({ label: fb.label, weight: tags.length ? 0.25 : fb.weight });
  }

  const size = 148;
  const cx = 74;
  const cy = 74;
  const r = 42;
  const count = genes.length;

  const ringPoints = (scale: number) =>
    genes
      .map((_, i) => {
        const angle = (Math.PI * 2 * i) / count - Math.PI / 2;
        return `${(cx + Math.cos(angle) * r * scale).toFixed(1)},${(cy + Math.sin(angle) * r * scale).toFixed(1)}`;
      })
      .join(" ");

  const polyPoints = genes
    .map((g, i) => {
      const val = pinSet.has(g.label)
        ? 1.0
        : banSet.has(g.label)
          ? 0.14
          : Math.max(0.18, Math.min(1.0, g.weight));
      const angle = (Math.PI * 2 * i) / count - Math.PI / 2;
      return `${(cx + Math.cos(angle) * r * val).toFixed(1)},${(cy + Math.sin(angle) * r * val).toFixed(1)}`;
    })
    .join(" ");

  return (
    <svg
      viewBox={`0 0 ${size} ${size}`}
      className="w-[138px] h-[138px] shrink-0 block"
      role="img"
      aria-label="个人音乐脸谱六维雷达"
    >
      <polygon
        points={ringPoints(0.5)}
        fill="none"
        stroke={ringColor}
        strokeWidth="1"
        strokeDasharray="2.5 2"
      />
      <polygon
        points={ringPoints(1.0)}
        fill="none"
        stroke={ringColor}
        strokeWidth="1"
        strokeDasharray="2.5 2"
      />
      <polygon
        points={polyPoints}
        fill={polyFill}
        stroke={polyStroke}
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
      {genes.map((g, i) => {
        const angle = (Math.PI * 2 * i) / count - Math.PI / 2;
        const lx = cx + Math.cos(angle) * (r + 17);
        const ly = cy + Math.sin(angle) * (r + 13);
        const isPin = pinSet.has(g.label);
        const isBan = banSet.has(g.label);
        const display = g.label.length > 4 ? `${g.label.slice(0, 4)}…` : g.label;
        return (
          <text
            key={`${g.label}-${i}`}
            x={lx.toFixed(1)}
            y={ly.toFixed(1)}
            textAnchor="middle"
            dominantBaseline="middle"
            fontSize="11.5"
            fontWeight={isPin ? "700" : "500"}
            fill={isPin ? pinColor : isBan ? banColor : labelDefault}
          >
            {display}
          </text>
        );
      })}
    </svg>
  );
}
