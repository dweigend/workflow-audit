import { fileURLToPath } from "node:url";
import adapter from "@sveltejs/adapter-node";
import { sveltekit } from "@sveltejs/kit/vite";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

const ajv = fileURLToPath(new URL("./node_modules/ajv", import.meta.url));

export default defineConfig({
  plugins: [
    tailwindcss(),
    sveltekit({ adapter: adapter() }),
  ],
  // `@workflow-audit/contracts` is linked from the repository. Resolve its validator
  // dependency from this package so a standalone install is enough.
  resolve: { alias: [{ find: /^ajv(\/.*)?$/, replacement: `${ajv}$1` }] },
  server: { fs: { allow: ["../../packages/contracts", "../../services/audit-engine/profiles"] } },
  ssr: { external: ["bun:sqlite"] },
  build: { rollupOptions: { external: ["bun:sqlite"] } },
  worker: { format: "es" },
});
