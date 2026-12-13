/**
 * Post-edit quality extension (project-local, lncrawler monorepo).
 *
 * - After a successful edit/write, runs scripts/agent-post-edit.sh on
 *   the file (ruff format + check --fix, then ruff check + ty for Python;
 *   oxlint for frontend TS/TSX) and appends its output to the tool
 *   result, marking the result as an error when findings remain so the
 *   model notices.
 *
 * Runs are serialized per file. See docs/extensions.md in pi-coding-agent
 * for the tool_result contract used here.
 */

import { existsSync } from "node:fs";
import { isAbsolute, join, resolve } from "node:path";

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
	// Serialize post-edit runs per file: chain each run after the previous
	// one for the same path, so parallel edits to one file cannot race
	// ruff format / ty against each other.
	const chains = new Map<string, Promise<unknown>>();

	pi.on("tool_result", async (event, ctx) => {
		if (event.toolName !== "edit" && event.toolName !== "write") {
			return undefined;
		}
		if (event.isError) return undefined;

		const input = event.input as { path?: unknown };
		const filePath = typeof input.path === "string" ? input.path : undefined;
		if (!filePath) return undefined;

		const script = join(ctx.cwd, "scripts", "agent-post-edit.sh");
		if (!existsSync(script)) return undefined;

		const absPath = isAbsolute(filePath) ? filePath : resolve(ctx.cwd, filePath);

		const previous = chains.get(absPath) ?? Promise.resolve();
		const run = previous.then(async () => {
			const result = await pi.exec("bash", [script, absPath], {
				signal: ctx.signal,
				timeout: 60_000,
			});
			const output = `${result.stdout}${result.stderr}`.trim();
			return { code: result.code, output };
		});
		// Keep the chain alive even if this run rejects.
		chains.set(absPath, run.catch(() => undefined));

		let outcome: { code: number; output: string };
		try {
			outcome = await run;
		} catch {
			return undefined;
		}
		if (!outcome.output) {
			// Clean and silent (e.g. unrelated file types): mark error only
			// if the script itself reported failure without output.
			return outcome.code === 2 ? { isError: true } : undefined;
		}

		const content = [
			...event.content,
			{
				type: "text" as const,
				text: `\n\n[post-edit check${outcome.code === 2 ? " — findings remain" : ""}]\n${outcome.output}`,
			},
		];
		return {
			content,
			...(outcome.code === 2 ? { isError: true } : {}),
		};
	});
}
