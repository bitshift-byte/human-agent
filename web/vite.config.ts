import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const BACKEND_ORIGIN = process.env.HUMAN_AGENT_API || "http://127.0.0.1:8765";
const BACKEND_HOST = new URL(BACKEND_ORIGIN).host;

export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          "vendor-react": ["react", "react-dom", "zustand"],
          "vendor-graph": ["@xyflow/react", "@dagrejs/dagre"],
          "vendor-markdown": ["streamdown", "@streamdown/cjk"],
        },
      },
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: BACKEND_ORIGIN,
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq) => {
            proxyReq.setHeader("host", BACKEND_HOST);
            if (proxyReq.getHeader("origin")) {
              proxyReq.setHeader("origin", BACKEND_ORIGIN);
            }
          });
        },
      },
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
    proxy: {
      "/api": {
        target: BACKEND_ORIGIN,
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq) => {
            proxyReq.setHeader("host", BACKEND_HOST);
            if (proxyReq.getHeader("origin")) {
              proxyReq.setHeader("origin", BACKEND_ORIGIN);
            }
          });
        },
      },
    },
  },
});
