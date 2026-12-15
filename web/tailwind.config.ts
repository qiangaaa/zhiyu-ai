import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        brand: "var(--brand)", ink: "var(--ink)", muted: "var(--muted)",
        card: "var(--card)", line: "var(--line)", bg: "var(--bg)",
      },
      borderRadius: { card: "var(--radius)" },
    },
  },
  plugins: [],
} satisfies Config;
