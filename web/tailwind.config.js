/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        // Zemin mavi-arduvaz; notr siyah degil. Panel/cizgi ayrimi golgeyle
        // degil yalnizca ton farkiyla yapilir - bu bir alet paneli, kart seti degil.
        void: "#0B111A",
        panel: "#111926",
        raise: "#16202F",
        rule: "#1D2836",
        ink: "#E2E8F1",
        dim: "#7D8CA3",
        faint: "#4E5C72",
        // Piyasa renkleri: alis/satis. Kimlik vurgusu bilerek bunlardan ayri.
        bid: "#2FBF9B",
        ask: "#E4685C",
        // Kimlik vurgusu: canlilik, secim, TWAP penceresi.
        pulse: "#8B7CF6",
        warn: "#E8A33D",
      },
      fontFamily: {
        sans: ["'IBM Plex Sans'", "Segoe UI", "system-ui", "sans-serif"],
        mono: ["'IBM Plex Mono'", "ui-monospace", "Consolas", "monospace"],
      },
      fontSize: {
        micro: ["0.6875rem", { lineHeight: "1rem", letterSpacing: "0.01em" }],
      },
    },
  },
  plugins: [],
};
