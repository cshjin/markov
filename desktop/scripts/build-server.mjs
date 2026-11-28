import { build } from "esbuild"

await build({
  entryPoints: ["src/server.ts"],
  outfile: "dist/server.mjs",
  platform: "node",
  format: "esm",
  bundle: true,
  external: ["@opencode/plugin"],
})
