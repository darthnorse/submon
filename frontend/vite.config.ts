import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  build: {
    // The security policy of SubMon allows no `data:` address.
    assetsInlineLimit: 0,
    license: { fileName: "licenses.md" },
  },
  server: {
    // Host stays as the browser sent it, or SubMon would refuse every change as coming from another page.
    proxy: { "/api": process.env.SUBMON_URL ?? "http://127.0.0.1:8383" },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: "src/test-setup.ts",
    maxWorkers: 2,
    restoreMocks: true,
    unstubGlobals: true,
  },
});
