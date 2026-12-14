#!/usr/bin/env node
// Gzip bundle budgets (.size-limit.json), run by `npm run bundle:check`
// after `vite build`.
//
// size-limit sums every file a glob matches, so a second match (stale
// output the build did not clean, a renamed chunk) would silently change
// what a budget measures, and zero matches would measure nothing. Fail
// loudly unless each configured glob matches exactly one built file, then
// hand over to size-limit and propagate its exit code.

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CONFIG = path.join(ROOT, '.size-limit.json');
const SIZE_LIMIT = path.join(ROOT, 'node_modules', '.bin', 'size-limit');

const globToRegExp = (glob) =>
    new RegExp(`^${glob.replace(/[.*+?^${}()|[\]\\]/g, (c) => (c === '*' ? '.*' : `\\${c}`))}$`);

function checkExactlyOneFilePerGlob() {
    const entries = JSON.parse(fs.readFileSync(CONFIG, 'utf8'));
    let ok = true;
    for (const entry of entries) {
        const glob = entry.path;
        const dir = path.resolve(ROOT, path.dirname(glob));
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
            process.stderr.write(
                `bundle-size: ${glob} must match exactly one file in ${path.relative(ROOT, dir)}, ` +
                    `found ${matches.length}${found}\n`,
            );
            ok = false;
        }
    }
    return ok;
}

if (!checkExactlyOneFilePerGlob()) {
    process.exit(1);
}

const result = spawnSync(SIZE_LIMIT, [], { cwd: ROOT, stdio: 'inherit' });
if (result.error) {
    process.stderr.write(`bundle-size: failed to run size-limit: ${result.error.message}\n`);
    process.exit(1);
}
process.exit(result.status ?? 1);
