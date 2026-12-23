export function Logo({ size = 32 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <circle cx="16" cy="16" r="15" fill="var(--x-0f1c2b)" stroke="var(--x-24405f)" />
      <path d="M16 4v24M4 16h24" stroke="var(--x-24405f)" strokeWidth="1" />
      <circle cx="16" cy="16" r="6" fill="none" stroke="var(--x-5aaeff)" strokeWidth="2" />
      <circle cx="16" cy="16" r="2" fill="var(--x-5aaeff)" />
    </svg>
  )
}

/** Mark plus wordmark. Fixed artwork: sizes and colours are part of the logo,
 *  so they do not follow the UI type scale. */
export function Brand() {
  return (
    <span className="flex items-center gap-2.5">
      <Logo />
      <span className="flex flex-col">
        <span className="text-[15px] font-extrabold tracking-[0.16em] text-head [font-stretch:125%]">MERIDIAN</span>
        <span className="font-mono text-[10px] tracking-[0.16em] text-[var(--logo-sub)]">RESILIENCE OS</span>
      </span>
    </span>
  )
}
