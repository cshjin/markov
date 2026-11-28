import { Plugin } from "@opencode/plugin/gui"
import definition from "./native/index.ts"
import main from "./native/main.ts"
import setup from "./native/renderer.tsx"

export default Plugin.define({ ...definition, main, setup })
