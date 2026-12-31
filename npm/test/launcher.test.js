"use strict";
// The npx launcher: finding uv, the pinned download, consent, and running Chief of Staff.

const assert = require("node:assert/strict");
const childProcess = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const launcher = require("../lib/launcher.js");

const BIN = path.join(__dirname, "..", "bin", "chiefofstaff.js");
const PLATFORM = process.platform;
const EXE = PLATFORM === "win32" ? ".exe" : "";

/** A fresh empty folder, removed after the test. */
function tempDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "chief-npx-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** An executable stand-in at `dir/name` (with .exe on Windows). */
function fakeProgram(dir, name) {
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${name}${EXE}`);
  fs.writeFileSync(file, "#!/bin/sh\n");
  fs.chmodSync(file, 0o755);
  return file;
}

test("the release is the newest unless a version is pinned", () => {
  assert.equal(launcher.chiefRelease({}), "latest");
  assert.equal(launcher.chiefRelease({ CHIEFOFSTAFF_VERSION: " 0.1.81 " }), "0.1.81");
  for (const bad of [">=0.1", "0.1.81; rm -rf ~", "0.1.81 --with evil", "v0.1.81"]) {
    assert.throws(() => launcher.chiefRelease({ CHIEFOFSTAFF_VERSION: bad }), /CHIEFOFSTAFF_VERSION/);
  }
});

test("uvx on PATH comes first, then uv on PATH, and neither changes PATH", (t) => {
  const home = tempDir(t);
  const first = path.join(home, "first");
  const second = path.join(home, "second");
  const uv = fakeProgram(first, "uv");
  const uvx = fakeProgram(second, "uvx");
  const env = { PATH: [first, second].join(path.delimiter) };
  assert.deepEqual(launcher.findUv({ env, home, platform: PLATFORM }), { command: uvx, args: [], dir: "", source: "path" });
  fs.rmSync(uvx);
  assert.deepEqual(launcher.findUv({ env, home, platform: PLATFORM }), { command: uv, args: ["tool", "run"], dir: "", source: "path" });
});

test("uv where its installer puts it is found off PATH, and goes first on Chief of Staff's", (t) => {
  const home = tempDir(t);
  const local = path.join(home, ".local", "bin");
  const uvx = fakeProgram(local, "uvx");
  const env = { PATH: path.join(home, "elsewhere") };
  const found = launcher.findUv({ env, home, platform: PLATFORM });
  assert.deepEqual(found, { command: uvx, args: [], dir: local, source: "installed" });
  const child = launcher.childEnv(env, found.dir);
  assert.equal(child.PATH, [local, path.join(home, "elsewhere")].join(path.delimiter));
});

test("the launcher's own uv is found once downloaded; none at all is null", (t) => {
  const home = tempDir(t);
  const env = { PATH: "", XDG_CACHE_HOME: path.join(home, "cache"), LOCALAPPDATA: path.join(home, "local") };
  assert.equal(launcher.findUv({ env, home, platform: PLATFORM }), null);
  const own = launcher.ownUvDir(launcher.cacheDir(env, home, PLATFORM));
  const uvx = fakeProgram(own, "uvx");
  assert.deepEqual(launcher.findUv({ env, home, platform: PLATFORM }), { command: uvx, args: [], dir: own, source: "cache" });
});

test("a file named uvx that can't run is not uv", { skip: PLATFORM === "win32" }, (t) => {
  const home = tempDir(t);
  const dir = path.join(home, "bin");
  fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir, "uvx"), "");
  fs.chmodSync(path.join(dir, "uvx"), 0o644);
  assert.equal(launcher.findUv({ env: { PATH: dir }, home, platform: PLATFORM }), null);
});

test("PATH keeps its own spelling (Windows' Path), and an empty one becomes the folder", () => {
  const dir = path.join(path.sep, "opt", "uv");
  assert.deepEqual(launcher.childEnv({ Path: "a", OTHER: "1" }, dir), { Path: `${dir}${path.delimiter}a`, OTHER: "1" });
  assert.deepEqual(launcher.childEnv({}, dir), { PATH: dir });
  assert.deepEqual(launcher.childEnv({ PATH: "a" }, ""), { PATH: "a" });
});

test("the cache folder follows each system's convention", () => {
  const home = path.join(path.sep, "home", "me");
  assert.equal(launcher.cacheDir({}, home, "darwin"), path.join(home, "Library", "Caches", "chiefofstaff"));
  assert.equal(launcher.cacheDir({}, home, "linux"), path.join(home, ".cache", "chiefofstaff"));
  const xdg = path.join(path.sep, "xdg");
  assert.equal(launcher.cacheDir({ XDG_CACHE_HOME: xdg }, home, "linux"), path.join(xdg, "chiefofstaff"));
  assert.equal(launcher.cacheDir({ XDG_CACHE_HOME: "relative" }, home, "linux"), path.join(home, ".cache", "chiefofstaff"));
  const local = path.join(path.sep, "Users", "me", "AppData", "Local");
  assert.equal(launcher.cacheDir({ LOCALAPPDATA: local }, home, "win32"), path.join(local, "chiefofstaff", "Cache"));
});

test("every pinned uv archive has a checksum and a release URL; other systems have none", () => {
  for (const key of Object.keys(launcher.UV_ARCHIVES)) {
    const [platform, arch] = key.split("-");
    const archive = launcher.uvArchive(platform, arch);
    assert.match(archive.sha256, /^[0-9a-f]{64}$/);
    assert.equal(archive.url, `https://github.com/astral-sh/uv/releases/download/${launcher.UV_VERSION}/${archive.name}`);
    assert.ok(archive.name.endsWith(platform === "win32" ? ".zip" : ".tar.gz"), archive.name);
  }
  assert.equal(launcher.uvArchive("freebsd", "x64"), null);
  assert.equal(launcher.uvArchive("linux", "ia32"), null);
});

/** A .tar.gz laid out like uv's (a folder holding uv and uvx), and its archive entry. */
function uvLikeArchive(t) {
  const dir = tempDir(t);
  const inner = path.join(dir, "src", "uv-test-target");
  for (const name of ["uv", "uvx"]) fakeProgram(inner, name);
  const file = path.join(dir, "uv-test-target.tar.gz");
  // Windows' own tar, as the launcher uses: Git for Windows' GNU tar takes C: for a host.
  const tar = PLATFORM === "win32" ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe") : "tar";
  const made = childProcess.spawnSync(tar, ["-czf", file, "-C", path.join(dir, "src"), "uv-test-target"]);
  assert.equal(made.status, 0, String(made.stderr));
  const data = fs.readFileSync(file);
  return { data, archive: { name: "uv-test-target.tar.gz", sha256: launcher.sha256(data) } };
}

test("a download that matches its checksum is unpacked into the launcher's own folder", (t) => {
  const { data, archive } = uvLikeArchive(t);
  const cache = path.join(tempDir(t), "cache");
  const dir = launcher.installUv(data, archive, cache, PLATFORM);
  assert.equal(dir, launcher.ownUvDir(cache));
  for (const name of ["uv", "uvx"]) {
    const file = path.join(dir, `${name}${EXE}`);
    assert.ok(fs.statSync(file).isFile(), file);
    if (PLATFORM !== "win32") assert.equal(fs.statSync(file).mode & 0o777, 0o755);
  }
  // Only the finished folder is left: no half-unpacked work beside it.
  assert.deepEqual(fs.readdirSync(cache), [path.basename(dir)]);
  // A second launcher that finishes later keeps the first one's copy.
  assert.equal(launcher.installUv(data, archive, cache, PLATFORM), dir);
});

test("a download that doesn't match its checksum is refused and leaves nothing", (t) => {
  const { data, archive } = uvLikeArchive(t);
  const cache = path.join(tempDir(t), "cache");
  const tampered = Buffer.concat([data, Buffer.from("x")]);
  assert.throws(() => launcher.installUv(tampered, archive, cache, PLATFORM), /didn't match its pinned checksum/);
  assert.equal(fs.existsSync(cache), false);
});

test("uv is downloaded only with CHIEFOFSTAFF_YES=1 or the owner's yes on a terminal", async () => {
  const asked = [];
  const ask = async (question) => {
    asked.push(question);
    return false;
  };
  assert.equal(await launcher.consent({ CHIEFOFSTAFF_YES: "1" }, "/cache/uv", { interactive: false, ask }), true);
  assert.equal(await launcher.consent({}, "/cache/uv", { interactive: false, ask }), false);
  assert.equal(await launcher.consent({ CHIEFOFSTAFF_YES: "yes" }, "/cache/uv", { interactive: false, ask }), false);
  assert.deepEqual(asked, []);
  assert.equal(await launcher.consent({}, "/cache/uv", { interactive: true, ask }), false);
  assert.equal(asked.length, 1);
  assert.match(asked[0], /\/cache\/uv/);
  assert.match(asked[0], /\[Y\/n\]/);
});

/**
 * A stand-in uvx: Node itself under that name, with a preload that writes what it was given
 * (its arguments and PATH's first folder) and exits with `code` before any script runs.
 */
function recordingUvx(t, dir, code) {
  const root = tempDir(t);
  const record = path.join(root, "record.json");
  const preload = path.join(root, "preload.js");
  fs.writeFileSync(
    preload,
    `const path = require("node:path");
if (path.basename(process.argv0).startsWith("uvx")) {
  const key = Object.keys(process.env).find((k) => k.toUpperCase() === "PATH");
  require("node:fs").writeFileSync(${JSON.stringify(record)}, JSON.stringify({
    // Node made the first argument a path to a script; its name is what uvx was given.
    args: [path.basename(process.argv[1]), ...process.argv.slice(2)], first: (process.env[key] || "").split(path.delimiter)[0],
  }));
  process.exit(${code});
}
`,
  );
  fs.mkdirSync(dir, { recursive: true });
  const uvx = path.join(dir, `uvx${EXE}`);
  if (PLATFORM === "win32") fs.copyFileSync(process.execPath, uvx);
  else fs.symlinkSync(process.execPath, uvx);
  return { record, nodeOptions: `--require ${JSON.stringify(preload)}` };
}

test("npx chiefofstaff runs uvx chiefofstaff@latest with its arguments and exits as it does", (t) => {
  const home = tempDir(t);
  const bin = path.join(home, "bin");
  const { record, nodeOptions } = recordingUvx(t, bin, 3);
  const env = { ...process.env, NODE_OPTIONS: nodeOptions, CHIEFOFSTAFF_VERSION: "" };
  const key = Object.keys(env).find((k) => k.toUpperCase() === "PATH") || "PATH";
  env[key] = `${bin}${path.delimiter}${env[key] || ""}`;
  const done = childProcess.spawnSync(process.execPath, [BIN, "--demo", "--port", "0"], { env, encoding: "utf8" });
  assert.equal(done.status, 3, done.stderr);
  const seen = JSON.parse(fs.readFileSync(record, "utf8"));
  assert.deepEqual(seen.args.slice(-4), ["chiefofstaff@latest", "--demo", "--port", "0"]);
});

/** PATH as an empty folder, so no uv of this machine's is found (the launcher needs none). */
function withoutUv(t, env) {
  for (const key of Object.keys(env)) if (key.toUpperCase() === "PATH") delete env[key];
  env.PATH = tempDir(t);
}

test("uv found off PATH goes first on Chief of Staff's PATH, and a pinned release is run", (t) => {
  const home = tempDir(t);
  const local = path.join(home, ".local", "bin");
  const { record, nodeOptions } = recordingUvx(t, local, 0);
  const env = {
    ...process.env,
    HOME: home,
    USERPROFILE: home,
    UV_INSTALL_DIR: "",
    XDG_BIN_HOME: "",
    NODE_OPTIONS: nodeOptions,
    CHIEFOFSTAFF_VERSION: "0.1.81",
  };
  withoutUv(t, env);
  const done = childProcess.spawnSync(process.execPath, [BIN, "--help"], { env, encoding: "utf8" });
  assert.equal(done.status, 0, done.stderr);
  const seen = JSON.parse(fs.readFileSync(record, "utf8"));
  assert.deepEqual(seen.args.slice(-2), ["chiefofstaff@0.1.81", "--help"]);
  assert.equal(seen.first, local);
});

test("with no uv and no terminal, it says how to get uv and downloads nothing", (t) => {
  const home = tempDir(t);
  const env = {
    ...process.env,
    HOME: home,
    USERPROFILE: home,
    LOCALAPPDATA: path.join(home, "local"),
    XDG_CACHE_HOME: path.join(home, "cache"),
    UV_INSTALL_DIR: "",
    XDG_BIN_HOME: "",
    CHIEFOFSTAFF_YES: "",
  };
  withoutUv(t, env);
  const done = childProcess.spawnSync(process.execPath, [BIN, "--demo"], { env, encoding: "utf8", stdio: "pipe" });
  assert.equal(done.status, 1);
  assert.match(done.stderr, /Install uv \(https:\/\/docs\.astral\.sh\/uv\/getting-started\/installation\/\)/);
  assert.match(done.stderr, /CHIEFOFSTAFF_YES=1/);
  assert.equal(fs.readdirSync(home).filter((name) => name !== "local" && name !== "cache").length, 0);
  assert.equal(fs.existsSync(path.join(home, "cache")), false);
  assert.equal(fs.existsSync(path.join(home, "Library")), false);
});

test("a bad pinned version stops before anything runs", () => {
  const env = { ...process.env, CHIEFOFSTAFF_VERSION: "0.1.81; echo hi" };
  const done = childProcess.spawnSync(process.execPath, [BIN, "--demo"], { env, encoding: "utf8" });
  assert.equal(done.status, 2);
  assert.match(done.stderr, /CHIEFOFSTAFF_VERSION must be a release/);
});

test("the package's license is the repository's", () => {
  const read = (file) => fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
  assert.equal(read(path.join(__dirname, "..", "LICENSE")), read(path.join(__dirname, "..", "..", "LICENSE")));
});
