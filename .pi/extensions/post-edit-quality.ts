/**
 * Post-edit quality extension (project-local, lncrawler monorepo).
 *
 * - Blocks edit/write to tool-configuration files (pyproject.toml and
 *   uv.lock anywhere in the repo, .pre-commit-config.yaml,
 *   scripts/check.sh, scripts/agent-post-edit.sh, .pi/extensions/**,
 *   .claude/settings.json, lncrawler-frontend/.oxlintrc.json and
 *   tsconfig*.json, .git-blame-ignore-revs). The agent must ask the user
 *   instead of editing those silently -- see AGENTS.md "Quality checks".
 * - After a successful edit/write, runs scripts/agent-post-edit.sh on
 *   the file (ruff format + check --fix, then ruff check + ty for Python;
 *   oxlint for frontend TS/TSX) and appends its output to the tool
 *   result, marking the result as an error when findings remain so the
 *   model notices.
 *
 * Runs are serialized per file. See docs/extensions.md in pi-coding-agent
 * for the tool_call / tool_result contracts used here.
 */

import { existsSync } from "node:fs";
import { basename, isAbsolute, join, relative, resolve } from "node:path";

import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";

/** Repo-relative paths that must never be edited without asking the user. */
const PROTECTED_EXACT = new Set([
	".pre-commit-config.yaml",
	"scripts/check.sh",
	"scripts/agent-post-edit.sh",
	".claude/settings.json",
	".git-blame-ignore-revs",
	"lncrawler-frontend/.oxlintrc.json",
]);

/** Basenames protected at any depth inside the repo. */
const PROTECTED_BASENAMES = new Set(["pyproject.toml", "uv.lock"]);

function toPosix(p: string): string {
	return p.split("\\").join("/");
}

/** Repo-relative POSIX path for `path` (resolved against cwd), or "" if outside. */
function repoRelative(cwd: string, path: string): string {
	const abs = isAbsolute(path) ? path : resolve(cwd, path);
	const rel = toPosix(relative(cwd, abs));
	return rel.startsWith("../") || rel === ".." ? "" : rel;
}

function isProtected(cwd: string, path: string): boolean {
	const rel = repoRelative(cwd, path);
	if (!rel) return false;
	if (PROTECTED_BASENAMES.has(basename(rel))) return true;
	if (PROTECTED_EXACT.has(rel)) return true;
	if (rel.startsWith(".pi/extensions/")) return true;
	if (/^lncrawler-frontend\/tsconfig[^/]*\.json$/.test(rel)) return true;
	return false;
}

export default function (pi: ExtensionAPI) {
	// Serialize post-edit runs per file: chain each run after the previous
	// one for the same path, so parallel edits to one file cannot race
	// ruff format / ty against each other.
	const chains = new Map<string, Promise<unknown>>();

	pi.on("tool_call", async (event, ctx) => {
		if (!isToolCallEventType("edit", event) && !isToolCallEventType("write", event)) {
			return undefined;
		}
		const path = event.input.path;
		if (typeof path !== "string" || !isProtected(ctx.cwd, path)) {
			return undefined;
		}
		const reason =
			`"${path}" is a protected tool-configuration file. ` +
			"Do not edit it yourself: explain the change you want and ask the user " +
			"(see AGENTS.md, \"Quality checks\").";
		if (ctx.hasUI) {
			ctx.ui.notify(`Blocked edit to protected file: ${path}`, "warning");
		}
		return { block: true, reason };
	});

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
