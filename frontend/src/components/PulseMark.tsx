export function PulseMark({ size = 28, color = "#e0303f" }: { size?: number; color?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden>
      <rect x="1" y="1" width="30" height="30" rx="7" fill="#16304f" />
      <polyline points="4,17 10,17 13,9 17,24 20,13 22,17 28,17" fill="none" stroke={color} strokeWidth="2.4"
        strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
