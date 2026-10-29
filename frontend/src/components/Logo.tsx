export function LogoMark({ className = "h-8 w-8" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden>
      <rect width="32" height="32" rx="8" fill="rgb(var(--brand))" />
      <path d="M9 21V11l7 6 7-6v10" fill="none" stroke="rgb(var(--brand-ink))" strokeWidth="2.6"
        strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="16" cy="17" r="2" fill="#7fe0d2" />
    </svg>
  );
}

export function Logo({ inverted = false }: { inverted?: boolean }) {
  return (
    <span className="flex items-center gap-2.5">
      <LogoMark />
      <span className={`text-[15px] font-semibold tracking-tight ${inverted ? "text-white" : "text-ink"}`}>
        MEDNEXUS <span className={inverted ? "text-[#7fe0d2]" : "text-brand"}>AI</span>
      </span>
    </span>
  );
}
