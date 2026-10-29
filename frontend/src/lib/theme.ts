export type Theme = "light" | "dark" | "system";

export function applyTheme(theme: Theme) {
  const root = document.documentElement;
  if (theme === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", theme);
  try {
    localStorage.setItem("mednexus-theme", theme);
  } catch {
    /* storage unavailable */
  }
}

export function initialTheme(): Theme {
  try {
    const t = localStorage.getItem("mednexus-theme");
    if (t === "light" || t === "dark" || t === "system") return t;
  } catch {
    /* storage unavailable */
  }
  return "system";
}
