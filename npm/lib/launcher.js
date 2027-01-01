"use strict";
// `npx chiefofstaff`: Chief of Staff is a Python app, published on PyPI. This runs it with uv's
// `uvx` (as the README's `uvx chiefofstaff@latest` does): the owner's own uv when there is one,
// else uv downloaded once, with their OK, into a cache folder of its own and checked against the
// checksums pinned here. Nothing is installed anywhere else; no shell profile is changed.
// Only Node's own modules: the launcher has no dependencies to trust.

const childProcess = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const readline = require("node:readline");

const PACKAGE = "chiefofstaff";
const UV_VERSION = "0.14.0";
// uv 0.14.0's release archives (github.com/astral-sh/uv, 2026-12-17) and their sha256, by
// Node's platform and arch. Linux takes the static (musl) build: it runs on glibc systems too.
const UV_ARCHIVES = {
  "darwin-arm64": ["uv-aarch64-apple-darwin.tar.gz", "9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1"],
  "darwin-x64": ["uv-x86_64-apple-darwin.tar.gz", "07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45"],
  "linux-arm64": ["uv-aarch64-unknown-linux-musl.tar.gz", "b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c"],
  "linux-x64": ["uv-x86_64-unknown-linux-musl.tar.gz", "faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08"],
  "win32-arm64": ["uv-aarch64-pc-windows-msvc.zip", "8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404"],
  "win32-x64": ["uv-x86_64-pc-windows-msvc.zip", "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"],
};
const UV_RELEASES = "https://github.com/astral-sh/uv/releases/download";
const UV_INSTALL_DOCS = "https://docs.astral.sh/uv/getting-started/installation/";
// The archives are 15–19 MB: two minutes is enough on a slow connection, and a dead one fails
// rather than hanging the terminal.
const DOWNLOAD_TIMEOUT_MS = 120_000;
// A Chief of Staff release, as PyPI numbers them (or "latest"): never an installer expression.
const RELEASE = /^(latest|[0-9]+(\.[0-9]+){1,3})$/;

/**
 * A program's file name on this platform.
 * @param {string} name
 * @param {string} platform
 * @returns {string}
 */
function exe(name, platform) {
  return platform === "win32" ? `${name}.exe` : name;
}

/**
 * The name of the PATH variable in `env` (Windows spells it `Path`).
 * @param {Record<string, string | undefined>} env
 * @returns {string}
 */
function pathKey(env) {
  return Object.keys(env).find((key) => key.toUpperCase() === "PATH") || "PATH";
}

/**
 * Whether `file` is a program that can be run.
 * @param {string} file
 * @param {string} platform
 * @returns {boolean}
 */
function runnable(file, platform) {
  try {
    if (!fs.statSync(file).isFile()) return false;
    if (platform !== "win32") fs.accessSync(file, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

/**
 * Where uv's own installer puts it when it isn't on PATH yet (a terminal opened before the
 * install, or an agent's shell that reads no profile): $UV_INSTALL_DIR, $XDG_BIN_HOME,
 * ~/.local/bin, and ~/.cargo/bin (older installers).
 * @param {Record<string, string | undefined>} env
 * @param {string} home
 * @returns {string[]}
 */
function knownUvDirs(env, home) {
  return [env.UV_INSTALL_DIR, env.XDG_BIN_HOME, path.join(home, ".local", "bin"), path.join(home, ".cargo", "bin")]
    .filter((dir) => typeof dir === "string" && dir !== "");
}

/**
 * The cache folder the launcher keeps a downloaded uv in.
 * @param {Record<string, string | undefined>} env
 * @param {string} home
 * @param {string} platform
 * @returns {string}
 */
function cacheDir(env, home, platform) {
  if (platform === "darwin") return path.join(home, "Library", "Caches", PACKAGE);
  if (platform === "win32") return path.join(env.LOCALAPPDATA || path.join(home, "AppData", "Local"), PACKAGE, "Cache");
  const xdg = env.XDG_CACHE_HOME;
  return path.join(xdg && path.isAbsolute(xdg) ? xdg : path.join(home, ".cache"), PACKAGE);
}

/**
 * Where the pinned uv lives once downloaded.
 * @param {string} cache
 * @returns {string}
 */
function ownUvDir(cache) {
  return path.join(cache, `uv-${UV_VERSION}`);
}

/**
 * The uv to run Chief of Staff with: `uvx` on PATH; else `uv` on PATH (`uv tool run`); else
 * one where uv's installer puts it; else the launcher's own download. `dir` is set when that
 * folder is not on PATH, so it goes first on Chief of Staff's: its update and its Claude set-up
 * look for uv there. null when there is none.
 * @param {{env: Record<string, string | undefined>, home: string, platform: string}} where
 * @returns {{command: string, args: string[], dir: string, source: string} | null}
 */
function findUv({ env, home, platform }) {
  const onPath = (env[pathKey(env)] || "").split(path.delimiter).filter(Boolean);
  for (const dir of onPath) {
    const uvx = path.join(dir, exe("uvx", platform));
    if (runnable(uvx, platform)) return { command: uvx, args: [], dir: "", source: "path" };
  }
  for (const dir of onPath) {
    const uv = path.join(dir, exe("uv", platform));
    if (runnable(uv, platform)) return { command: uv, args: ["tool", "run"], dir: "", source: "path" };
  }
  const own = ownUvDir(cacheDir(env, home, platform));
  for (const dir of [...knownUvDirs(env, home), own]) {
    const uvx = path.join(dir, exe("uvx", platform));
    if (runnable(uvx, platform)) return { command: uvx, args: [], dir, source: dir === own ? "cache" : "installed" };
  }
  return null;
}

/**
 * The release of Chief of Staff to run: $CHIEFOFSTAFF_VERSION, else the newest.
 * @param {Record<string, string | undefined>} env
 * @returns {string}
 */
function chiefRelease(env) {
  const wanted = (env.CHIEFOFSTAFF_VERSION || "latest").trim();
  if (!RELEASE.test(wanted)) {
    throw new Error(`CHIEFOFSTAFF_VERSION must be a release such as 0.1.81 (or "latest"), not ${JSON.stringify(wanted)}.`);
  }
  return wanted;
}

/**
 * Chief of Staff's own environment: `dir` first on PATH when uv is not on it.
 * @param {Record<string, string | undefined>} env
 * @param {string} dir
 * @returns {Record<string, string | undefined>}
 */
function childEnv(env, dir) {
  if (!dir) return { ...env };
  const key = pathKey(env);
  const rest = env[key] || "";
  return { ...env, [key]: rest ? `${dir}${path.delimiter}${rest}` : dir };
}

/**
 * The archive of the pinned uv for this machine, or null where uv publishes none.
 * @param {string} platform
 * @param {string} arch
 * @returns {{name: string, sha256: string, url: string} | null}
 */
function uvArchive(platform, arch) {
  const found = UV_ARCHIVES[`${platform}-${arch}`];
  if (!found) return null;
  const [name, sha256] = found;
  return { name, sha256, url: `${UV_RELEASES}/${UV_VERSION}/${name}` };
}

/**
 * The sha256 of `data`, in hex.
 * @param {Buffer} data
 * @returns {string}
 */
function sha256(data) {
  return crypto.createHash("sha256").update(data).digest("hex");
}

/**
 * The first file named `name` under `dir` (uv's archives hold it in a folder, or at the top).
 * @param {string} dir
 * @param {string} name
 * @returns {string}
 */
function findFile(dir, name) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isFile() && entry.name === name) return full;
    if (entry.isDirectory()) {
      const inner = findFile(full, name);
      if (inner) return inner;
    }
  }
  return "";
}

/**
 * The tar that unpacks uv's archive: GNU or BSD tar on macOS and Linux; on Windows its own
 * bsdtar (System32\tar.exe, which reads zip too) rather than a GNU tar that Git for Windows may
 * put first on PATH.
 * @param {Record<string, string | undefined>} env
 * @param {string} platform
 * @returns {string}
 */
function tarCommand(env, platform) {
  if (platform !== "win32") return "tar";
  const own = path.join(env.SystemRoot || env.SYSTEMROOT || "C:\\Windows", "System32", "tar.exe");
  return fs.existsSync(own) ? own : "tar";
}

/**
 * Put the pinned uv into `cache` from its archive's bytes: refused unless they match the pinned
 * sha256. Unpacked beside it first, then moved into place in one rename, so a download cut
 * short never leaves a uv that half works. Returns the folder holding `uv` and `uvx`.
 * @param {Buffer} data
 * @param {{name: string, sha256: string}} archive
 * @param {string} cache
 * @param {string} platform
 * @returns {string}
 */
function installUv(data, archive, cache, platform) {
  const got = sha256(data);
  if (got !== archive.sha256) {
    throw new Error(`The uv download didn't match its pinned checksum (got ${got}), so it wasn't used.`);
  }
  fs.mkdirSync(cache, { recursive: true });
  const work = fs.mkdtempSync(path.join(cache, ".uv-"));
  try {
    const file = path.join(work, archive.name);
    fs.writeFileSync(file, data);
    const unpacked = path.join(work, "unpacked");
    fs.mkdirSync(unpacked);
    const flags = archive.name.endsWith(".zip") ? "-xf" : "-xzf";
    const done = childProcess.spawnSync(tarCommand(process.env, platform), [flags, file, "-C", unpacked], { stdio: "pipe" });
    if (done.error || done.status !== 0) {
      const why = done.error ? done.error.message : String(done.stderr || "").trim();
      throw new Error(`Couldn't unpack uv: ${why}`);
    }
    const ready = path.join(work, "bin");
    fs.mkdirSync(ready);
    for (const name of ["uv", "uvx"]) {
      const found = findFile(unpacked, exe(name, platform));
      if (!found) throw new Error(`The uv archive has no ${exe(name, platform)}.`);
      fs.copyFileSync(found, path.join(ready, exe(name, platform)));
      fs.chmodSync(path.join(ready, exe(name, platform)), 0o755);
    }
    const target = ownUvDir(cache);
    try {
      fs.renameSync(ready, target);
    } catch (error) {
      // Another launcher finished first: its copy is the same pinned uv.
      if (!runnable(path.join(target, exe("uvx", platform)), platform)) throw error;
    }
    return target;
  } finally {
    fs.rmSync(work, { recursive: true, force: true });
  }
}

/**
 * The archive's bytes, from GitHub.
 * @param {string} url
 * @returns {Promise<Buffer>}
 */
async function download(url) {
  const reply = await fetch(url, { signal: AbortSignal.timeout(DOWNLOAD_TIMEOUT_MS), redirect: "follow" });
  if (!reply.ok) throw new Error(`Downloading uv failed: HTTP ${reply.status} from ${url}`);
  return Buffer.from(await reply.arrayBuffer());
}

/**
 * Ask a yes/no question on the terminal; Enter means yes.
 * @param {string} question
 * @returns {Promise<boolean>}
 */
function ask(question) {
  const lines = readline.createInterface({ input: process.stdin, output: process.stderr });
  return new Promise((resolve) => {
    lines.question(question, (answer) => {
      lines.close();
      resolve(/^\s*(y|yes)?\s*$/i.test(answer));
    });
  });
}

/**
 * Whether the launcher may download uv: yes with CHIEFOFSTAFF_YES=1; on a terminal, the
 * owner's answer; never otherwise (an agent's or a script's run says how instead).
 * @param {Record<string, string | undefined>} env
 * @param {string} target
 * @param {{interactive: boolean, ask: (question: string) => Promise<boolean>}} io
 * @returns {Promise<boolean>}
 */
async function consent(env, target, io) {
  if (env.CHIEFOFSTAFF_YES === "1") return true;
  if (!io.interactive) return false;
  return io.ask(
    "Chief of Staff is a Python app that runs through uv, which isn't on this computer.\n" +
      `Download uv ${UV_VERSION} (about 17 MB, from github.com/astral-sh/uv) into ${target}?\n` +
      "uv then downloads Chief of Staff, and Python if you need it, into uv's own folders (about\n" +
      "200 MB). Your PATH and shell profile stay as they are. [Y/n] ",
  );
}

/**
 * Run Chief of Staff and exit as it does: the terminal's Ctrl-C reaches it directly (the same
 * process group); a SIGTERM or SIGHUP sent to the launcher alone is passed on.
 * @param {string} command
 * @param {string[]} args
 * @param {Record<string, string | undefined>} env
 */
function run(command, args, env) {
  const child = childProcess.spawn(command, args, { stdio: "inherit", env });
  const forward = (signal) => {
    if (child.exitCode === null && child.signalCode === null) child.kill(signal);
  };
  process.on("SIGINT", () => {});
  process.on("SIGTERM", () => forward("SIGTERM"));
  if (process.platform !== "win32") process.on("SIGHUP", () => forward("SIGHUP"));
  child.on("error", (error) => {
    process.stderr.write(`Couldn't start ${command}: ${error.message}\n`);
    process.exit(1);
  });
  child.on("exit", (code, signal) => {
    if (signal) {
      process.removeAllListeners(signal);
      process.kill(process.pid, signal);
      return;
    }
    process.exit(code === null ? 1 : code);
  });
}

/**
 * The launcher: find or fetch uv, then run `uvx chiefofstaff@<release> <args>`.
 * @param {string[]} argv the arguments after `chiefofstaff`, passed to Chief of Staff as they are
 * @returns {Promise<void>}
 */
async function main(argv) {
  const env = process.env;
  const platform = process.platform;
  const home = os.homedir();
  let release;
  try {
    release = chiefRelease(env);
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exit(2);
  }
  let uv = findUv({ env, home, platform });
  if (!uv) {
    const archive = uvArchive(platform, process.arch);
    if (!archive) {
      process.stderr.write(`uv publishes no build for ${platform}-${process.arch}. Install uv yourself (${UV_INSTALL_DOCS}), then run this again.\n`);
      process.exit(1);
    }
    const cache = cacheDir(env, home, platform);
    const interactive = Boolean(process.stdin.isTTY && process.stderr.isTTY);
    if (!(await consent(env, ownUvDir(cache), { interactive, ask }))) {
      process.stderr.write(
        interactive
          ? `Nothing was downloaded. To install uv yourself: ${UV_INSTALL_DOCS}\n`
          : `Chief of Staff runs through uv, which isn't on this computer. Install uv (${UV_INSTALL_DOCS}), ` +
              `or run this again with CHIEFOFSTAFF_YES=1 to let it download uv ${UV_VERSION} into ${ownUvDir(cache)}.\n`,
      );
      process.exit(1);
    }
    process.stderr.write(`Downloading uv ${UV_VERSION}…\n`);
    let dir;
    try {
      dir = installUv(await download(archive.url), archive, cache, platform);
    } catch (error) {
      process.stderr.write(`${error.message}\nNothing was installed. To install uv yourself: ${UV_INSTALL_DOCS}\n`);
      process.exit(1);
    }
    process.stderr.write(`uv ${UV_VERSION} is ready in ${dir}. Starting Chief of Staff (its first start takes a minute)…\n`);
    uv = { command: path.join(dir, exe("uvx", platform)), args: [], dir, source: "cache" };
  }
  run(uv.command, [...uv.args, `${PACKAGE}@${release}`, ...argv], childEnv(env, uv.dir));
}

module.exports = {
  UV_ARCHIVES,
  UV_VERSION,
  cacheDir,
  chiefRelease,
  childEnv,
  consent,
  findUv,
  installUv,
  main,
  ownUvDir,
  sha256,
  uvArchive,
};
