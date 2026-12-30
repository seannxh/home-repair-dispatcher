import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

/** Puts the styles inside the page. A separate file would hold back the loading screen until it arrived. */
function stylesInPage(): Plugin {
  return {
    name: "styles-in-page",
    apply: "build",
    transformIndexHtml: {
      order: "post",
      handler: (html, { bundle }) =>
        html.replace(/<link rel="stylesheet"[^>]*href="\/([^"]+)"[^>]*>/g, (link, name) => {
          const file = bundle?.[name];
          return file?.type === "asset" ? `<style>${file.source}</style>` : link;
        }),
    },
  };
}

export default defineConfig({
  plugins: [react(), stylesInPage()],
  server: { proxy: { "/api": "http://127.0.0.1:8000" } },
});
