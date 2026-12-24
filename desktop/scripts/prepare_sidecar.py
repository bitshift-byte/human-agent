"""Stage a verified, relocatable CPython engine for the Tauri desktop bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
TAURI = SCRIPTS.parent / "src-tauri"
ENGINE = TAURI / "engine"
MARKER = ".human-agent-staged.json"
CARGO_TEST_MARKER = ".human-agent-cargo-test-fixture"
LOCK = SCRIPTS / "requirements.lock"
PYTHON_VERSION = "3.13.18"
RIPGREP_VERSION = "16.0.0"
TARGETS = {
    "aarch64-apple-darwin": (
        "cpython-3.13.18-macos-aarch64-none", "aarch64-apple-darwin.tar.gz",
        "5a145656d5067144001bfce6648767fd3254599aa736f1ffdb7fb907760b8ca1",
    ),
    "x86_64-pc-windows-msvc": (
        "cpython-3.13.18-windows-x86_64-none", "x86_64-pc-windows-msvc.zip",
        "f418ae83e63046a94a7b5f3a44bf3a169f66e689164856ecee02547131c73931",
    ),
    "x86_64-unknown-linux-gnu": (
        "cpython-3.13.18-linux-x86_64-gnu", "x86_64-unknown-linux-musl.tar.gz",
        "54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0",
    ),
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*command: str | Path, cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, check=True, cwd=cwd, env=env)


def rust_host() -> str:
    version = subprocess.check_output(["rustc", "-vV"], text=True)
    target = next(line.removeprefix("host: ") for line in version.splitlines() if line.startswith("host: "))
    if target not in TARGETS:
        raise ValueError(f"尚无该构建目标的固定运行时 {target}")
    return target


def executable(python: Path, windows: bool) -> Path:
    return python / ("python.exe" if windows else "bin/python3.13")


def install_python(python: Path, staging: Path, target: str, uv: str) -> None:
    python_key, _, _ = TARGETS[target]
    managed = staging / "managed"
    run(
        uv, "--no-config", "python", "install", "--install-dir", managed, "--no-bin", "--no-registry",
        "--python-downloads-json-url", SCRIPTS / "python-downloads.json", python_key,
    )
    (managed / python_key).rename(python)
    windows = target.endswith("windows-msvc")
    binary = executable(python, windows)
    site_packages = python / ("Lib/site-packages" if windows else "lib/python3.13/site-packages")
    run(
        uv, "--no-config", "pip", "install", "--python", binary, "--target", site_packages,
        "--require-hashes", "--only-binary", ":all:", "--index-url", "https://pypi.org/simple", "-r", LOCK,
    )
    # The runtime wheel installs a native executable into the target's script directory.
    monty = "monty.exe" if windows else "monty"
    scripts_dirs = (site_packages / "Scripts", site_packages / "bin", python / "Scripts")
    installed = next((folder / monty for folder in scripts_dirs if (folder / monty).is_file()), None)
    destination = binary.parent / monty
    if installed is not None:
        installed.rename(destination)
    if not destination.is_file():
        raise FileNotFoundError(f"未找到已固定版本的 Monty 可执行文件 {monty}")


def fetch_ripgrep(destination: Path, staging: Path, target: str) -> None:
    _, archive_suffix, checksum = TARGETS[target]
    archive_name = f"ripgrep-{RIPGREP_VERSION}-{archive_suffix}"
    url = f"https://github.com/BurntSushi/ripgrep/releases/download/{RIPGREP_VERSION}/{archive_name}"
    archive_path = staging / archive_name
    with urllib.request.urlopen(url, timeout=120) as response, archive_path.open("wb") as output:
        if not response.geturl().startswith("https://"):
            raise ValueError("ripgrep 下载必须使用 HTTPS")
        shutil.copyfileobj(response, output)
    if digest(archive_path) != checksum:
        raise ValueError(f"ripgrep 下载内容与固定校验值不符 {archive_name}")
    filename = "rg.exe" if archive_suffix.endswith(".zip") else "rg"
    if archive_suffix.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as archive:
            entries = {Path(item.filename).name: item for item in archive.infolist() if not item.is_dir()}
            (destination / filename).write_bytes(archive.read(entries[filename]))
            save_licenses(destination, entries, lambda name: archive.read(entries[name]))
    else:
        with tarfile.open(archive_path) as archive:
            entries = {Path(item.name).name: item for item in archive.getmembers() if item.isfile()}

            def read(name: str) -> bytes:
                member = archive.extractfile(entries[name])
                if member is None:
                    raise ValueError(f"未找到 ripgrep 分发文件 {name}")
                with member:
                    return member.read()

            (destination / filename).write_bytes(read(filename))
            save_licenses(destination, entries, read)
    (destination / filename).chmod(0o755)


def save_licenses(destination: Path, entries, read) -> None:
    files = entries.keys() & {"COPYING", "LICENSE-MIT", "UNLICENSE"}
    if not files:
        raise ValueError("ripgrep 分发文件缺少许可文本")
    licenses = destination / "licenses" / "ripgrep"
    licenses.mkdir(parents=True)
    for name in sorted(files):
        (licenses / name).write_bytes(read(name))


def install_bubblewrap(destination: Path) -> None:
    # CI installs the non-setuid Ubuntu package from its signed archive.
    binary = Path("/usr/bin/bwrap")
    if not binary.is_file() or binary.stat().st_mode & (stat.S_ISUID | stat.S_ISGID):
        raise ValueError("请为 Linux 发行包安装 Ubuntu 的无 setuid bubblewrap 软件包")
    help_text = subprocess.check_output([binary, "--help"], text=True)
    if not all(flag in help_text for flag in ("--disable-userns", "--unshare-pid", "--size")):
        raise ValueError("Linux 构建使用的 Bubblewrap 缺少必要的隔离选项")
    shutil.copyfile(binary, destination / "bwrap")
    (destination / "bwrap").chmod(0o755)
    licenses = destination / "licenses" / "bubblewrap"
    licenses.mkdir(parents=True)
    shutil.copyfile("/usr/share/doc/bubblewrap/copyright", licenses / "copyright")
    for filename in ("LGPL-2", "LGPL-2.1", "LICENSE"):
        common = Path("/usr/share/common-licenses") / filename
        if common.is_file():
            shutil.copyfile(common, licenses / filename)


def stage_application(destination: Path) -> None:
    frontend = ROOT / "web" / "dist"
    if not (frontend / "index.html").is_file():
        raise ValueError("打包前需要运行 npm --prefix web run build")
    destination.mkdir()
    excluded = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "*.db", "*.db-wal", "*.db-shm", ".env", ".env.*")
    shutil.copyfile(ROOT / "run.py", destination / "run.py")
    shutil.copytree(ROOT / "human_agent", destination / "human_agent", ignore=excluded)
    shutil.copytree(frontend, destination / "web" / "dist", ignore=excluded)


def make_launcher(target: str, staging: Path) -> None:
    suffix = ".exe" if target.endswith("windows-msvc") else ""
    filename = f"human-agent-engine-{target}{suffix}"
    binary = staging / filename
    run("rustc", "--edition", "2021", "-C", "opt-level=2", "-C", "strip=symbols",
        TAURI / "launcher.rs", "-o", binary)
    output = TAURI / "binaries"
    output.mkdir(exist_ok=True)
    os.replace(binary, output / filename)


def is_cargo_test_engine(path: Path) -> bool:
    return path.is_dir() and (path / CARGO_TEST_MARKER).is_file() and not (path / MARKER).is_file()


def stage_cargo_test_fixtures(target: str) -> None:
    """Satisfy tauri-build path checks for `cargo test` without a full engine stage.

    `cargo test` compiles the desktop shell through `build.rs`, which requires the
    configured externalBin, resources, and frontendDist paths to exist. Full
    packaging still uses the default prepare flow after a real web build.
    """
    with tempfile.TemporaryDirectory(prefix=".stage-cargo-test-", dir=TAURI) as temporary:
        make_launcher(target, Path(temporary))
    if ENGINE.is_symlink():
        raise ValueError(f"不覆盖符号链接 {ENGINE}")
    if not (ENGINE / MARKER).is_file():
        if ENGINE.exists() and not is_cargo_test_engine(ENGINE) and any(ENGINE.iterdir()):
            raise ValueError(f"不覆盖未由脚本生成的目录 {ENGINE}")
        ENGINE.mkdir(exist_ok=True)
        (ENGINE / CARGO_TEST_MARKER).write_text("cargo-test\n", encoding="utf-8")
    frontend = ROOT / "web" / "dist"
    frontend.mkdir(parents=True, exist_ok=True)
    index = frontend / "index.html"
    if not index.is_file():
        index.write_text("<!doctype html><title>desktop-rust-checks</title>\n", encoding="utf-8")


def smoke(engine: Path, target: str, staging: Path) -> None:
    windows = target.endswith("windows-msvc")
    python = executable(engine / "python", windows)
    restricted = staging / "clean-path"
    restricted.mkdir()
    env = {"PATH": str(restricted), "HOME": str(restricted), "USERPROFILE": str(restricted),
           "PYTHONDONTWRITEBYTECODE": "1"}
    for variable in ("SystemRoot", "WINDIR"):
        if variable in os.environ:
            env[variable] = os.environ[variable]
    source = """
import importlib.util
import pathlib
import shutil
import sqlite3
import sys
import tempfile
from zoneinfo import ZoneInfo

import keyring
import run
from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceFiles, build_command_sandbox

assert sys.version_info[:3] == (3, 13, 18)
assert importlib.util.find_spec("redis") is None
assert shutil.which("docker") is None and shutil.which("git") is None
assert ZoneInfo("Asia/Shanghai")
assert sqlite3.connect(":memory:").execute("select 6 * 7").fetchone() == (42,)
with tempfile.TemporaryDirectory() as folder:
    result, receipt = build_command_sandbox("microvm").execute(
        WorkspaceFiles(pathlib.Path(folder).resolve()), "python3 -c 'print(6 * 7)'",
    )
    assert receipt["exit_code"] == 0 and "42" in result, (result, receipt)
print("已通过独立 Python、SQLite、随包 Monty 与无 Git / Docker / Redis 依赖冒烟")
"""
    run(python, "-E", "-s", "-B", "-c", source, cwd=engine / "app", env=env)
    native = engine / "app" / "human_agent" / "bin" / ("rg.exe" if windows else "rg")
    run(native, "--version", env=env)


def replace_generated(source: Path, target: Path, backup: Path) -> None:
    if target.exists():
        target.rename(backup)
    try:
        source.rename(target)
    except OSError:
        if backup.exists():
            backup.rename(target)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv", default="uv", help="uv executable (0.6.13 or newer)")
    parser.add_argument("--refresh-app", action="store_true", help="Refresh application sources after an initial stage")
    parser.add_argument(
        "--for-cargo-test",
        action="store_true",
        help="Only stage the sidecar launcher and path fixtures required by cargo test / tauri-build",
    )
    args = parser.parse_args()
    target = rust_host()
    if args.for_cargo_test:
        if args.refresh_app:
            raise ValueError("--for-cargo-test 不能与 --refresh-app 同时使用")
        stage_cargo_test_fixtures(target)
        print(f"已准备 {target} cargo test 夹具", flush=True)
        return 0
    identity = {"target": target, "requirements": digest(LOCK), "python_downloads": digest(SCRIPTS / "python-downloads.json")}
    if ENGINE.is_symlink():
        raise ValueError(f"不覆盖未由脚本生成的目录 {ENGINE}")
    if ENGINE.exists() and not (ENGINE / MARKER).is_file():
        if is_cargo_test_engine(ENGINE):
            shutil.rmtree(ENGINE)
        else:
            raise ValueError(f"不覆盖未由脚本生成的目录 {ENGINE}")
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=TAURI) as temporary:
        staging = Path(temporary)
        if args.refresh_app:
            if not (ENGINE / MARKER).is_file() or json.loads((ENGINE / MARKER).read_text()) != identity:
                raise ValueError("运行时或依赖已经变化，请重新完整打包")
            app = staging / "app"
            stage_application(app)
            shutil.copytree(ENGINE / "app" / "human_agent" / "bin", app / "human_agent" / "bin")
            replace_generated(app, ENGINE / "app", staging / "old-app")
            smoke(ENGINE, target, staging)
        else:
            engine = staging / "engine"
            engine.mkdir()
            install_python(engine / "python", staging, target, args.uv)
            stage_application(engine / "app")
            tools = engine / "app" / "human_agent" / "bin"
            tools.mkdir(exist_ok=True)
            fetch_ripgrep(tools, staging, target)
            if target.endswith("linux-gnu"):
                install_bubblewrap(tools)
            smoke(engine, target, staging)
            (engine / MARKER).write_text(json.dumps(identity), encoding="utf-8")
            replace_generated(engine, ENGINE, staging / "old-engine")
        make_launcher(target, staging)
    print(f"已准备 {target} 独立运行时 {ENGINE}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
