import { defineConfig } from "vite";
import { fileURLToPath } from "node:url";

export default defineConfig({
  resolve: { dedupe: ["react", "react-dom", "zustand"] },
  esbuild: { jsx: "automatic" },
  server: {
    fs: { allow: [fileURLToPath(new URL("..", import.meta.url))] },
    proxy: { "/demo-api": "http://127.0.0.1:8766" },
  },
  preview: { proxy: { "/demo-api": "http://127.0.0.1:8766" } },
  build: {
    rollupOptions: {
      input: {
        main: fileURLToPath(new URL("index.html", import.meta.url)),
        demo: fileURLToPath(new URL("demo.html", import.meta.url)),
        overview: fileURLToPath(new URL("overview.html", import.meta.url)),
        tour: fileURLToPath(new URL("tour.html", import.meta.url)),
      },
    },
  },
});
