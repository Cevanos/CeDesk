#!/usr/bin/env node
// Repository integrity guard.
//
// Fails when the tree shows signs of the remote-code loader that was injected
// in December 2026 (an `init` file run by `node init && ...`, an obfuscated
// payload hidden after whitespace at the end of eslint.config.mjs, and a
// weakened .gitignore), or of the same technique in another form.
//
// It uses only Node built-ins and reads files without running any of them, so
// it is safe to run before `npm ci`, lint or build. CI and the pre-commit hook
// run it first.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { basename, extname } from "node:path";

const problems = [];
const fail = (file, why) => problems.push(`${file}: ${why}`);

const files = execFileSync("git", ["ls-files", "-z"], { encoding: "utf8" })
  .split("\0")
  .filter(Boolean);

const read = (f) => {
  try {
    return readFileSync(f, "utf8");
  } catch {
    return null; // deleted in the working tree but still in the index
  }
};

// 1. Files that have no business in this repository.
const FORBIDDEN_EXT = new Set([".bat", ".cmd", ".ps1", ".vbs", ".exe", ".dll", ".scr", ".jar"]);
for (const f of files) {
  if (f === "init" || basename(f) === "config.bat") fail(f, "known loader file");
  if (FORBIDDEN_EXT.has(extname(f).toLowerCase())) fail(f, "executable or script type not allowed");
  if (f === ".vscode/tasks.json" && /folderOpen/.test(read(f) ?? "")) {
    fail(f, "task runs automatically when the folder is opened");
  }
}

// 2. package.json scripts must not run repository files with node or use install hooks.
const pkg = JSON.parse(read("package.json"));
const scripts = pkg.scripts ?? {};
for (const hook of ["preinstall", "install", "postinstall", "preprepare", "postprepare"]) {
  if (scripts[hook]) fail("package.json", `"${hook}" script is not allowed`);
}
if (scripts.prepare && scripts.prepare !== "husky") {
  fail("package.json", `"prepare" must be "husky", found "${scripts.prepare}"`);
}
for (const [name, cmd] of Object.entries(scripts)) {
  if (/(^|&&|\|\||;)\s*node\s+[^-\s]/.test(cmd)) {
    fail("package.json", `script "${name}" runs a file with node: ${cmd}`);
  }
}

// 3. Code and config files: hidden or obfuscated content.
const CODE = /\.(c|m)?(j|t)sx?$|\.(ya?ml|sh)$/;
const CONFIG = /^[^/]*\.config\.(c|m)?(j|t)s$/;
const SKIP = /^(public\/|src\/lib\/api\/schema\.d\.ts$)/;
for (const f of files) {
  const isHook = f.startsWith(".husky/");
  if (SKIP.test(f) || !(CODE.test(f) || isHook)) continue;
  const text = read(f);
  if (text === null) continue;
  text.split("\n").forEach((line, i) => {
    if (line.length > 1000) fail(`${f}:${i + 1}`, `line is ${line.length} characters long`);
    if (/\S[ \t]{40,}\S/.test(line))
      fail(`${f}:${i + 1}`, "code hidden after a long run of spaces");
  });
  if (/(\\u[0-9a-fA-F]{4}){3}|(\\x[0-9a-fA-F]{2}){3}/.test(text)) {
    fail(f, "contains obfuscated escape sequences");
  }
  if (CONFIG.test(f) && /createRequire|child_process|\beval\s*\(|new Function\s*\(/.test(text)) {
    fail(f, "config file uses createRequire, child_process, eval or new Function");
  }
}

// 4. .gitignore must keep secrets and editor tasks out of the repository.
const ignore = (read(".gitignore") ?? "").split(/\r?\n/).map((l) => l.trim());
for (const line of [".env*", ".vscode/*"]) {
  if (!ignore.includes(line)) fail(".gitignore", `missing "${line}"`);
}
if (ignore.includes("config.bat")) fail(".gitignore", 'contains "config.bat"');

if (problems.length) {
  console.error("Integrity check failed. Do not run npm scripts in this checkout.\n");
  for (const p of problems) console.error(`  - ${p}`);
  console.error("\nSee SECURITY.md before continuing.");
  process.exit(1);
}
process.stdout.write(`Integrity check passed (${files.length} files).\n`);
