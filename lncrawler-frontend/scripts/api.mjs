#!/usr/bin/env node
// Typed API client for the lncrawler frontend.
//
// The backend owns lncrawler-api/openapi.yaml, generated on the host (uv run
// in lncrawler-api/, no Docker) by drf-spectacular then merged with the
// Ninja schema (merge_openapi). Orval (orval.config.ts)
// turns it into the committed client under src/generated/api/ (endpoints/
// and model/).
//
//   node scripts/api.mjs sync    regenerate openapi.yaml, then the client
//   node scripts/api.mjs check   fail if the schema or any generated file is out of date
//   node scripts/api.mjs fix     check; if out of date, sync and exit 1, so the
//                                commit stops and the changes get re-staged
//                                (the prek hook `openapi` runs this)

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const API_DIR = path.resolve(ROOT, '..', 'lncrawler-api');
const OPENAPI_YAML = path.join(API_DIR, 'openapi.yaml');
const GENERATED_DIR = path.join(ROOT, 'src', 'generated');
const GENERATED_API = path.join(GENERATED_DIR, 'api');
const ORVAL_BIN = path.join(ROOT, 'node_modules', 'orval', 'dist', 'bin', 'orval.mjs');

// Temporary paths removed on exit or on a signal, and the generators to stop on a signal.
const tempPaths = new Set();
const children = new Set();

function makeTempDir(prefix, parent = os.tmpdir()) {
    const dir = fs.mkdtempSync(path.join(parent, prefix));
    tempPaths.add(dir);
    return dir;
}

function removeTemp(target) {
    fs.rmSync(target, { recursive: true, force: true });
    tempPaths.delete(target);
}

// Ctrl+C reaches the generators too (same process group). Stop them, remove the
// temporary paths and exit with the shell's code for the signal. Synchronous on
// purpose: nothing runs after it.
function onSignal(signal) {
    for (const child of children) child.kill(signal);
    for (const target of tempPaths) fs.rmSync(target, { recursive: true, force: true });
    process.exit(signal === 'SIGINT' ? 130 : 143);
}
process.on('SIGINT', () => onSignal('SIGINT'));
process.on('SIGTERM', () => onSignal('SIGTERM'));

function run(command, args, { cwd = ROOT, env = process.env } = {}) {
    return new Promise((resolve) => {
        const child = spawn(command, args, { cwd, stdio: 'inherit', env });
        children.add(child);
        let settled = false;
        const finish = (ok, message) => {
            if (settled) return;
            settled = true;
            children.delete(child);
            if (message) process.stderr.write(message);
            resolve(ok);
        };
        child.on('error', (error) => finish(false, `openapi: failed to run ${command}: ${error.message}\n`));
        child.on('close', (code, signal) =>
            finish(code === 0, code === 0 ? '' : `openapi: ${command} exited with ${code ?? signal}\n`),
        );
    });
}

// drf-spectacular on the host. LOGS_DIR must be a writable directory of our
// own: lncrawler-api/logs/ is owned by root (written by the API container).
function spectacular(outFile, logsDir) {
    return run(
        'uv',
        ['run', 'python', 'manage.py', 'spectacular', '--validate', '--fail-on-warn', '--file', outFile],
        { cwd: API_DIR, env: { ...process.env, LOGS_DIR: logsDir, LOG_LEVEL: 'WARNING' } },
    );
}

// Merge the spectacular schema (still-DRF routes) with the Ninja schema
// (ported routes) into one OpenAPI 3.0 file. The merge rejects
// operationId/component collisions, so checking here -- before Orval, on
// both sync and check paths -- is what enforces component name uniqueness
// across the two generators.
function mergeOpenapi(inFile, outFile, logsDir) {
    return run(
        'uv',
        ['run', 'python', 'manage.py', 'merge_openapi', '--spectacular', inFile, '--out', outFile],
        { cwd: API_DIR, env: { ...process.env, LOGS_DIR: logsDir, LOG_LEVEL: 'WARNING' } },
    );
}

// Orval reads orval.config.ts. ORVAL_INPUT and ORVAL_OUT redirect it for the fresh tree.
function orval(inputYaml, outDir) {
    if (!fs.existsSync(ORVAL_BIN)) {
        process.stderr.write('openapi: orval is not installed, run npm ci in lncrawler-frontend/\n');
        return Promise.resolve(false);
    }
    const env = { ...process.env };
    if (inputYaml) env.ORVAL_INPUT = inputYaml;
    if (outDir) env.ORVAL_OUT = outDir;
    return run(process.execPath, [ORVAL_BIN], { env });
}

// Regenerates the schema and the client into temporary paths, then awaits
// fn(freshYaml, freshApi). freshApi sits next to src/generated/api, at the same
// depth, so its relative import of the mutator resolves to the same file.
// Returns fn's result, or null when a generator failed (its output is already on
// the terminal). Temporary paths are removed afterwards.
async function withFreshTree(fn) {
    const logsDir = makeTempDir('lncrawler-logs-');
    const yamlDir = makeTempDir('lncrawler-openapi-');
    const freshApi = makeTempDir('.api-tmp-', GENERATED_DIR);
    try {
        const freshYaml = path.join(yamlDir, 'openapi.yaml');
        const drfYaml = path.join(yamlDir, 'drf.yaml');
        if (!(await spectacular(drfYaml, logsDir))) return null;
        if (!(await mergeOpenapi(drfYaml, freshYaml, logsDir))) return null;
        if (!(await orval(freshYaml, freshApi))) return null;
        return await fn(freshYaml, freshApi);
    } finally {
        for (const dir of [logsDir, yamlDir, freshApi]) removeTemp(dir);
    }
}

// Moves fresh into place at target in renames. The old target is moved aside
// first and put back if the second rename fails.
function swapDir(fresh, target) {
    const old = `${target}.old-${process.pid}`;
    const hadOld = fs.existsSync(target);
    if (hadOld) {
        tempPaths.add(old);
        fs.renameSync(target, old);
    }
    try {
        fs.renameSync(fresh, target);
    } catch (error) {
        if (hadOld) fs.renameSync(old, target);
        throw error;
    }
    if (hadOld) removeTemp(old);
}

async function sync() {
    const result = await withFreshTree(async (freshYaml, freshApi) => {
        // Staged next to the committed schema. Renaming over it needs write access
        // to lncrawler-api/ only: a container run may have left the file root-owned.
        const stagedYaml = path.join(API_DIR, `.openapi.yaml.${process.pid}.tmp`);
        tempPaths.add(stagedYaml);
        try {
            fs.copyFileSync(freshYaml, stagedYaml);
            fs.renameSync(stagedYaml, OPENAPI_YAML);
            swapDir(freshApi, GENERATED_API);
        } finally {
            removeTemp(stagedYaml);
        }
        process.stdout.write(
            `openapi: wrote ${path.relative(ROOT, OPENAPI_YAML)} and ${path.relative(ROOT, GENERATED_API)}/\n`,
        );
        return true;
    });
    return result === true;
}

// Every file under dir, keyed by its path relative to dir.
function readTree(dir) {
    const files = new Map();
    if (!fs.existsSync(dir)) return files;
    const walk = (current) => {
        for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
            const full = path.join(current, entry.name);
            if (entry.isDirectory()) walk(full);
            else files.set(path.relative(dir, full).split(path.sep).join('/'), fs.readFileSync(full, 'utf8'));
        }
    };
    walk(dir);
    return files;
}

function diffTrees(committed, fresh) {
    const problems = [];
    for (const name of committed.keys()) {
        if (!fresh.has(name)) problems.push(`removed: ${name}`);
        else if (committed.get(name) !== fresh.get(name)) problems.push(`changed: ${name}`);
    }
    for (const name of fresh.keys()) {
        if (!committed.has(name)) problems.push(`added: ${name}`);
    }
    return problems.sort();
}

// Compares a fresh regeneration with the files on disk, untracked ones included
// (content comparison, not git's index). Returns null when a generator failed,
// otherwise the list of differences, empty when up to date.
function findDrift() {
    return withFreshTree(async (freshYaml, freshApi) => {
        const problems = [];
        const committedYaml = fs.existsSync(OPENAPI_YAML) ? fs.readFileSync(OPENAPI_YAML, 'utf8') : '';
        if (committedYaml !== fs.readFileSync(freshYaml, 'utf8')) {
            problems.push(`openapi: ${path.relative(ROOT, OPENAPI_YAML)} is out of date`);
        }
        for (const problem of diffTrees(readTree(GENERATED_API), readTree(freshApi))) {
            problems.push(`openapi: src/generated/api ${problem}`);
        }
        return problems;
    });
}

function report(problems) {
    for (const problem of problems) process.stderr.write(`${problem}\n`);
}

async function check() {
    const problems = await findDrift();
    if (problems === null) return false;
    if (problems.length === 0) {
        process.stdout.write('openapi: up to date\n');
        return true;
    }
    report(problems);
    process.stderr.write('openapi: generated files are out of date, run npm run api:sync\n');
    return false;
}

async function fix() {
    const problems = await findDrift();
    if (problems === null) return false;
    if (problems.length === 0) {
        process.stdout.write('openapi: up to date\n');
        return true;
    }
    report(problems);
    if (!(await sync())) return false;
    process.stdout.write('openapi: schema/client regenerated, re-stage the changes\n');
    // Deliberately a failure: the commit must stop so the regenerated files are staged.
    return false;
}

async function main() {
    const args = process.argv.slice(2);
    const commands = { sync, check, fix };
    const command = commands[args[0]];
    if (!command || args.length !== 1) {
        process.stderr.write('usage: node scripts/api.mjs <sync|check|fix>\n');
        process.exitCode = 1;
        return;
    }
    process.exitCode = (await command()) ? 0 : 1;
}

main();
