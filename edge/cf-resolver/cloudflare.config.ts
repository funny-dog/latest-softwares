import { bindings, defineConfig } from "cf/config";

export default defineConfig({
	worker: {
		name: "latest-softwares-edge-resolver",
		compatibilityDate: "2026-01-01",
		entrypoint: "worker.js",
		env: {
			CACHE_TTL_SECONDS: bindings.text("300"),
		},
	},
});
