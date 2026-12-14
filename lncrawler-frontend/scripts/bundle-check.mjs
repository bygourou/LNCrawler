#!/usr/bin/env node
// Gzip bundle budgets (.size-limit.json), run by `npm run bundle:check`.
//
// Builds into a fresh temp directory — never the real dist/, so a
// concurrent preview or build is not clobbered — then checks the budgets
// against that tree and removes it, whatever the outcome.
//
// size-limit sums every file a glob matches, so a second match (stale
// output a build did not clean, a renamed chunk) would silently change
// what a budget measures, and zero matches would measure nothing. Fail
// loudly unless each configured glob matches exactly one built file, then
// hand over to size-limit (via a generated config pointing at the temp
// tree) and propagate its exit code.
//
// Config shape supported, failed loudly otherwise: a non-empty array of
// entries whose `path` is a relative glob over a flat literal directory
// with `*` only in the basename — e.g. `dist/assets/index-*.js` (no `**`,
// no `..`, no glob characters in the directory). Paths are relative to a
// build-output root: the temp root in a full run, or the directory given
// to --check-only, which skips the build and the cleanup so the guard can
// be exercised against a staged tree.

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CONFIG = path.join(ROOT, '.size-limit.json');
const VITE_BIN = path.join(ROOT, 'node_modules', '.bin', 'vite');
const SIZE_LIMIT_BIN = path.join(ROOT, 'node_modules', '.bin', 'size-limit');

const fail = (message) => process.stderr.write(`bundle-size: ${message}\n`);

const globToRegExp = (glob) =>
    new RegExp(`^${glob.replace(/[.*+?^${}()|[\]\\]/g, (c) => (c === '*' ? '.*' : `\\${c}`))}$`);

function loadEntries() {
    let parsed;
    try {
        parsed = JSON.parse(fs.readFileSync(CONFIG, 'utf8'));
    } catch (error) {
        fail(`cannot read or parse ${path.relative(ROOT, CONFIG)}: ${error.message}`);
        return null;
    }
    if (!Array.isArray(parsed) || parsed.length === 0) {
        fail(`${path.relative(ROOT, CONFIG)} must be a non-empty array of {path, limit, gzip} entries`);
        return null;
    }
    let ok = true;
    parsed.forEach((entry, index) => {
        const label =
            entry && typeof entry === 'object' && typeof entry.name === 'string'
                ? `"${entry.name}"`
                : `#${index}`;
        const bad = (why) => {
            fail(
                `.size-limit.json entry ${label}: ${why} (got ${JSON.stringify(entry?.path)}); ` +
                    `supported shape is a flat literal directory with "*" only in the basename, ` +
                    `e.g. dist/assets/index-*.js`,
            );
            ok = false;
        };
        if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
            fail(`.size-limit.json entry ${label}: must be an object with a "path"`);
            ok = false;
            return;
        }
        const glob = entry.path;
        if (typeof glob !== 'string' || glob.length === 0) {
            bad('"path" must be a non-empty string');
        } else if (path.isAbsolute(glob)) {
            bad('"path" must be relative to the build-output root');
        } else if (glob.includes('**')) {
            bad('"**" is not supported');
        } else if (glob.split('/').includes('..')) {
            bad('".." segments are not supported');
        } else if (glob.endsWith('/')) {
            bad('"path" must name files, not a directory');
        } else if (/[*?[]/.test(path.dirname(glob))) {
            bad('glob characters are only supported in the basename, over a flat literal directory');
        }
    });
    return ok ? parsed : null;
}

function checkExactlyOneFilePerGlob(entries, outRoot) {
    let ok = true;
    for (const entry of entries) {
        const glob = entry.path;
        const dir = path.resolve(outRoot, path.dirname(glob));
        const pattern = globToRegExp(path.basename(glob));
        let names = [];
        try {
            names = fs.readdirSync(dir);
        } catch {
            names = [];
        }
        const matches = names.filter((name) => pattern.test(name)).sort();
        if (matches.length !== 1) {
            const found = matches.length > 0 ? ` (${matches.join(', ')})` : '';
            fail(`${glob} must match exactly one file in ${dir}, found ${matches.length}${found}`);
            ok = false;
        }
    }
    return ok;
}

function spawn(bin, args, extraEnv = {}) {
    const result = spawnSync(bin, args, {
        cwd: ROOT,
        env: { ...process.env, ...extraEnv },
        stdio: 'inherit',
    });
    if (result.error) {
        fail(`failed to run ${path.relative(ROOT, bin)}: ${result.error.message}`);
        return 1;
    }
    return result.status ?? 1;
}

function runSizeLimit(entries, outRoot, configDir) {
    const generated = entries.map((entry) => ({ ...entry, path: path.join(outRoot, entry.path) }));
    const generatedConfig = path.join(configDir, '.size-limit.json');
    fs.writeFileSync(generatedConfig, `${JSON.stringify(generated, null, 2)}\n`);
    return spawn(SIZE_LIMIT_BIN, ['--config', generatedConfig]);
}

function main() {
    const args = process.argv.slice(2);
    let checkOnlyRoot = null;
    if (args.length === 2 && args[0] === '--check-only') {
        checkOnlyRoot = path.resolve(args[1]);
    } else if (args.length !== 0) {
        fail('usage: node scripts/bundle-check.mjs [--check-only <build-output-root>]');
        return 1;
    }

    const entries = loadEntries();
    if (!entries) {
        return 1;
    }

    if (checkOnlyRoot) {
        const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'lncrawler-bundle-config-'));
        try {
            if (!checkExactlyOneFilePerGlob(entries, checkOnlyRoot)) {
                return 1;
            }
            return runSizeLimit(entries, checkOnlyRoot, configDir);
        } finally {
            fs.rmSync(configDir, { force: true, recursive: true });
        }
    }

    const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'lncrawler-bundle-'));
    try {
        // Fresh mkdtemp tree, so no --emptyOutDir: vite would refuse to
        // empty a directory outside the project root anyway, and the
        // finally below removes the whole tree after the check.
        const buildStatus = spawn(
            VITE_BIN,
            ['build', '--mode', 'production', '--outDir', path.join(tempRoot, 'dist')],
            { NODE_ENV: 'production' },
        );
        if (buildStatus !== 0) {
            return buildStatus;
        }
        if (!checkExactlyOneFilePerGlob(entries, tempRoot)) {
            return 1;
        }
        return runSizeLimit(entries, tempRoot, tempRoot);
    } finally {
        fs.rmSync(tempRoot, { force: true, recursive: true });
    }
}

process.exit(main());
