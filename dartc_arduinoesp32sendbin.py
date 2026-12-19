#!/usr/bin/env python3
"""
dartc-arduinoesp32sendbin — build sketch .ino một lần, nạp .bin cho ESP32-C6.

Ý tưởng:
  - Chọn một sketch Arduino và đặt cho nó một cái tên (profile).
  - Lần đầu nạp: tự build ra .bin rồi nạp.
  - Những lần sau: dùng lại .bin đã build cho nhanh.
  - Nếu file nguồn thay đổi: tự phát hiện và build lại .bin trước khi nạp.

Ví dụ:
  dartc-arduinoesp32sendbin add blink ~/Arduino/Blink
  dartc-arduinoesp32sendbin flash blink
  dartc-arduinoesp32sendbin serial
  dartc-arduinoesp32sendbin flash            # chọn tên bằng menu
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROG = "dartc-arduinoesp32sendbin"
# CDCOnBoot=cdc: cho Serial xuất ra USB Serial/JTAG để dartc-readserial đọc được.
DEFAULT_FQBN = "esp32:esp32:esp32c6:CDCOnBoot=cdc"
DEFAULT_FLASH_BAUD = 460800

# Các chip Espressif có USB CDC và menu CDCOnBoot.
CDC_CAPABLE = (
    "esp32c6", "esp32c61", "esp32c5", "esp32c3", "esp32c2",
    "esp32s3", "esp32s2", "esp32h2", "esp32h21", "esp32p4",
)


def upgrade_fqbn(fqbn: str | None) -> str:
    """Bật CDCOnBoot=cdc cho board có USB CDC nếu chưa có tùy chọn này."""
    fqbn = fqbn or DEFAULT_FQBN
    parts = fqbn.split(":")
    if len(parts) < 3 or parts[0] != "esp32":
        return fqbn
    board = parts[2]
    if not any(tag in board for tag in CDC_CAPABLE):
        return fqbn
    for opt in parts[3:]:
        if opt.split("=", 1)[0] == "CDCOnBoot":
            return fqbn
    return fqbn + ":CDCOnBoot=cdc"


# Tên board thân thiện -> FQBN. Dùng cho flash -d.
BOARDS: dict[str, tuple[str, str]] = {
    "esp32c6": ("esp32:esp32:esp32c6", "ESP32-C6 Dev Module"),
    "c6": ("esp32:esp32:esp32c6", "ESP32-C6 Dev Module"),
    "esp32c3": ("esp32:esp32:esp32c3", "ESP32-C3 Dev Module"),
    "c3": ("esp32:esp32:esp32c3", "ESP32-C3 Dev Module"),
    "wroom": ("esp32:esp32:esp32", "ESP32 Dev Module (WROOM)"),
    "esp32": ("esp32:esp32:esp32", "ESP32 Dev Module (WROOM)"),
    "esp32s3": ("esp32:esp32:esp32s3", "ESP32-S3 Dev Module"),
    "s3": ("esp32:esp32:esp32s3", "ESP32-S3 Dev Module"),
}
BOARD_ORDER = ("esp32c6", "esp32c3", "wroom", "esp32s3")


def resolve_board(value: str) -> str | None:
    """Nhận tên board (c6, c3, wroom…) hoặc FQBN đầy đủ; trả FQBN."""
    key = value.strip().lower()
    if ":" in key:
        return upgrade_fqbn(value.strip())
    entry = BOARDS.get(key)
    if not entry:
        err(f"Không biết board '{value}'. Chọn: " + ", ".join(BOARD_ORDER))
        return None
    return upgrade_fqbn(entry[0])


# --------------------------------------------------------------------------
# Đường dẫn trạng thái
# --------------------------------------------------------------------------
def state_dir() -> Path:
    env = os.environ.get("DARTC_ESP_STATE")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base).expanduser() / PROG
    return Path.home() / ".local" / "share" / PROG


def config_path() -> Path:
    return state_dir() / "profiles.json"


def cache_root() -> Path:
    return state_dir() / "cache"


# --------------------------------------------------------------------------
# Màu và in ấn
# --------------------------------------------------------------------------
def _color(code: str, text: str) -> str:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    return f"\033[{code}m{text}\033[0m"


def info(msg: str) -> None:
    print(_color("36", "•") + " " + msg)


def ok(msg: str) -> None:
    print(_color("32", "✓") + " " + msg)


def warn(msg: str) -> None:
    print(_color("33", "!") + " " + msg, file=sys.stderr)


def err(msg: str) -> None:
    print(_color("31", "✗") + " " + msg, file=sys.stderr)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def human_time(ts: float | None) -> str:
    if not ts:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


# --------------------------------------------------------------------------
# Cấu hình profile
# --------------------------------------------------------------------------
def load_config() -> dict:
    p = config_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except (OSError, json.JSONDecodeError) as e:
        warn(f"Không đọc được {p}: {e}. Dùng cấu hình rỗng.")
        data = {}
    data.setdefault("version", 1)
    data.setdefault("default", None)
    data.setdefault("profiles", {})
    changed = False
    for prof in data["profiles"].values():
        old = prof.get("fqbn")
        new = upgrade_fqbn(old)
        if new != old:
            prof["fqbn"] = new
            prof["build_hash"] = None  # buộc build lại với CDCOnBoot
            changed = True
    if changed:
        try:
            save_config(data)
        except OSError:
            pass
    return data


def save_config(cfg: dict) -> None:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".profiles-", dir=str(d))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, config_path())
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def valid_name(name: str) -> bool:
    return bool(name) and not name.startswith(".") and not re.search(r"[/\\]", name)


# --------------------------------------------------------------------------
# Tìm toolchain
# --------------------------------------------------------------------------
def _is_exec(p: str | None) -> bool:
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def find_arduino_cli() -> str | None:
    cands: list[str] = []
    if os.environ.get("ARDUINO_CLI"):
        cands.append(os.environ["ARDUINO_CLI"])
    if shutil.which("arduino-cli"):
        cands.append(shutil.which("arduino-cli"))
    cands.extend(sorted(glob.glob("/opt/arduino-ide*/resources/app/lib/backend/resources/arduino-cli"), reverse=True))
    cands.extend(sorted(glob.glob(str(Path.home() / ".arduino15" / "arduino-cli")), reverse=True))
    for c in cands:
        if _is_exec(c):
            return c
    return None


def _version_key(p: str) -> tuple:
    parts = re.split(r"[^0-9]+", str(Path(p).parent))
    return tuple(int(x) for x in parts if x)


def find_esptool() -> str | None:
    cands: list[str] = []
    if os.environ.get("ESPTOOL"):
        cands.append(os.environ["ESPTOOL"])
    for name in ("esptool", "esptool.py"):
        if shutil.which(name):
            cands.append(shutil.which(name))
    home = Path.home()
    for base in (
        home / ".arduino15" / "packages" / "esp32" / "tools" / "esptool_py",
        home / ".arduino15" / "packages" / "arduino" / "tools" / "esptool_py",
    ):
        for name in ("esptool", "esptool.py"):
            cands.extend(sorted(glob.glob(str(base / "*" / name)), key=_version_key, reverse=True))
    for c in cands:
        if _is_exec(c):
            return c
    return None


def find_readserial() -> str | None:
    if os.environ.get("DARTC_READSERIAL"):
        p = os.environ["DARTC_READSERIAL"]
        if _is_exec(p):
            return p
    p = shutil.which("dartc-readserial")
    if p:
        return p
    p = str(Path.home() / ".local" / "bin" / "dartc-readserial")
    return p if _is_exec(p) else None


def editor_argv() -> list[str]:
    """Lệnh mở editor. DARTC_EDITOR > nvim (LazyVim) > VISUAL/EDITOR > vim."""
    custom = os.environ.get("DARTC_EDITOR")
    if custom:
        parts = shlex.split(custom)
        if parts:
            return parts
    nvim = shutil.which("nvim")
    if nvim:
        return [nvim]
    for var in ("VISUAL", "EDITOR"):
        val = os.environ.get(var)
        if val:
            parts = shlex.split(val)
            if parts:
                return parts
    for name in ("vim", "nano", "vi"):
        p = shutil.which(name)
        if p:
            return [p]
    return ["vi"]


def main_ino(sketch: str | Path) -> Path:
    """File .ino chính của sketch (thường trùng tên thư mục)."""
    p = Path(sketch)
    primary = p / f"{p.name}.ino"
    if primary.is_file():
        return primary
    inos = sorted(p.glob("*.ino"))
    return inos[0] if inos else p


def open_editor(sketch: str | Path, replace: bool = False) -> int:
    """Mở sketch bằng LazyVim/nvim. replace=True thì thay tiến trình hiện tại."""
    argv = editor_argv()
    target = str(main_ino(sketch))
    info(f"Mở {target} bằng {Path(argv[0]).name}…")
    cmd = argv + [target]
    if replace:
        sys.stdout.flush()
        os.execvp(cmd[0], cmd)
        return 0
    return subprocess.run(cmd).returncode


def cli_version(cli: str) -> str:
    try:
        out = subprocess.run([cli, "version"], capture_output=True, text=True, timeout=20)
        for line in out.stdout.splitlines():
            if "Version:" in line:
                return line.split("Version:", 1)[1].strip().split()[0]
        return out.stdout.strip().splitlines()[0] if out.stdout.strip() else "unknown"
    except Exception:
        return "unknown"


# --------------------------------------------------------------------------
# Cổng serial
# --------------------------------------------------------------------------
def list_ports() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        real = os.path.realpath(path)
        if real in seen or not os.path.exists(real):
            return
        seen.add(real)
        found.append((path, real))

    for p in sorted(glob.glob("/dev/serial/by-id/*")):
        add(p)
    for p in sorted(glob.glob("/dev/ttyACM*")) + sorted(glob.glob("/dev/ttyUSB*")):
        add(p)
    return found


def _read_sysfs(path: str) -> str | None:
    try:
        with open(path, "r", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def port_label(path: str, real: str) -> str:
    name = os.path.basename(real)
    base = os.path.realpath(f"/sys/class/tty/{name}/device/..")
    product = _read_sysfs(os.path.join(base, "product"))
    manuf = _read_sysfs(os.path.join(base, "manufacturer"))
    if product:
        label = " ".join(x for x in (manuf, product) if x)
    else:
        label = os.path.basename(path)
    return f"{label}  →  {real}"


def port_holders(port: str) -> list[tuple[int, str]]:
    """Trả về các tiến trình đang mở cổng serial (để báo lỗi bận cổng rõ ràng)."""
    target = os.path.realpath(port)
    found: list[tuple[int, str]] = []
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return found
    for pid in pids:
        fddir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fddir)
        except OSError:
            continue
        holds = False
        for fd in fds:
            try:
                if os.readlink(os.path.join(fddir, fd)) == target:
                    holds = True
                    break
            except OSError:
                continue
        if not holds:
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            cmd = "?"
        found.append((int(pid), cmd))
    return found


def auto_port() -> str | None:
    ports = list_ports()
    if not ports:
        return None
    for path, _ in ports:
        low = path.lower()
        if "espressif" in low or "esp32" in low:
            return path
    for path, _ in ports:
        if "ttyACM" in path:
            return path
    return ports[0][0]


# --------------------------------------------------------------------------
# Sketch
# --------------------------------------------------------------------------
def resolve_sketch(raw: str) -> Path:
    p = Path(raw).expanduser().resolve()
    if p.is_file():
        if p.suffix.lower() != ".ino":
            raise SystemExit(f"Không phải file .ino: {p}")
        p = p.parent
    if not p.is_dir():
        raise SystemExit(f"Không tìm thấy sketch: {raw}")
    inos = list(p.glob("*.ino"))
    if not inos:
        raise SystemExit(f"Thư mục không có file .ino: {p}")
    primary = p / f"{p.name}.ino"
    if primary not in inos:
        warn(
            f"Tên thư mục '{p.name}' không khớp file .ino chính "
            f"({', '.join(x.name for x in inos)}). Arduino có thể báo lỗi."
        )
    return p


def discover_sketches() -> list[Path]:
    roots = [Path.home() / "Arduino"]
    cwd = Path.cwd().resolve()
    if cwd != Path.home().resolve():
        roots.append(cwd)
    found: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).relative_to(root).parts)
            if depth >= 3:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("build", "libraries", "hardware")]
            if any(f.endswith(".ino") for f in filenames):
                p = Path(dirpath).resolve()
                if str(p) not in seen:
                    seen.add(str(p))
                    found.append(p)
    return sorted(found)


def sketch_hash(sketch: Path, fqbn: str, cli_ver: str) -> str:
    h = hashlib.sha256()
    h.update(f"fqbn:{fqbn}\ncli:{cli_ver}\n".encode())
    skip_dirs = {".git", "build", ".build", "node_modules"}
    for root, dirs, files in os.walk(sketch):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))
        for name in sorted(files):
            fp = Path(root) / name
            if fp.suffix.lower() in (".bin", ".elf", ".map", ".hex"):
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            rel = fp.relative_to(sketch)
            h.update(f"{rel}\0{st.st_size}\0".encode())
            try:
                with open(fp, "rb") as f:
                    while True:
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        h.update(chunk)
            except OSError:
                pass
    return h.hexdigest()


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------
def out_dir(name: str) -> Path:
    return cache_root() / name / "out"


def build_path(name: str) -> Path:
    return cache_root() / name / "build"


def find_bin(name: str) -> Path | None:
    d = out_dir(name)
    if not d.is_dir():
        return None
    merged = sorted(d.glob("*.merged.bin"))
    if merged:
        return merged[0]
    inos = sorted(d.glob("*.ino.bin"))
    if inos:
        return inos[0]
    bins = sorted(d.glob("*.bin"))
    return bins[0] if bins else None


def load_flash_args(name: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Đọc flash_args do Arduino core tạo: offset + file, giữ nguyên NVS."""
    fp = build_path(name) / "flash_args"
    if not fp.is_file():
        return [], []
    try:
        lines = [x.strip() for x in fp.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except OSError:
        return [], []
    opts: list[str] = []
    pairs: list[tuple[str, str]] = []
    for line in lines:
        parts = line.split()
        if parts and parts[0].startswith("-"):
            opts.extend(parts)
            continue
        if len(parts) >= 2 and parts[0].startswith("0x"):
            candidate = build_path(name) / parts[1]
            if not candidate.is_file():
                candidate = out_dir(name) / parts[1]
            if candidate.is_file():
                pairs.append((parts[0], str(candidate)))
    return opts, pairs


def build_profile(cfg: dict, name: str, force: bool = False) -> dict:
    prof = cfg["profiles"][name]
    sketch = Path(prof["sketch"])
    fqbn = upgrade_fqbn(prof.get("fqbn"))
    prof["fqbn"] = fqbn
    cli = find_arduino_cli()
    if not cli:
        err("Không tìm thấy arduino-cli. Cài Arduino IDE hoặc đặt biến ARDUINO_CLI.")
        raise SystemExit(1)
    ver = cli_version(cli)
    current = sketch_hash(sketch, fqbn, ver)
    existing = find_bin(name)
    if (
        not force
        and existing
        and prof.get("build_hash") == current
        and prof.get("bin") == str(existing)
    ):
        info("Không có thay đổi — dùng lại .bin đã build.")
        return prof

    info(f"Build '{name}' ({fqbn}) từ {sketch}")
    if prof.get("build_hash") and prof.get("build_hash") != current:
        info("Phát hiện thay đổi trong sketch → build lại.")
    od = out_dir(name)
    bp = build_path(name)
    od.mkdir(parents=True, exist_ok=True)
    bp.mkdir(parents=True, exist_ok=True)
    cmd = [
        cli, "compile",
        "--fqbn", fqbn,
        "--build-path", str(bp),
        "--output-dir", str(od),
        str(sketch),
    ]
    t0 = time.time()
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        err("Build thất bại.")
        raise SystemExit(rc)
    elapsed = time.time() - t0
    binp = find_bin(name)
    if not binp:
        err("Build xong nhưng không thấy file .bin.")
        raise SystemExit(1)
    prof.update(
        {
            "fqbn": fqbn,
            "build_hash": current,
            "bin": str(binp),
            "bin_size": binp.stat().st_size,
            "built_at": time.time(),
            "build_seconds": round(elapsed, 1),
            "cli_version": ver,
        }
    )
    save_config(cfg)
    ok(f"Đã build {binp.name} ({human_size(prof['bin_size'])}) trong {elapsed:.1f}s")
    return prof


def needs_rebuild(cfg: dict, name: str) -> bool:
    prof = cfg["profiles"][name]
    binp = Path(prof.get("bin") or "")
    if not prof.get("bin") or not binp.is_file():
        return True
    cli = find_arduino_cli()
    if not cli:
        return False
    current = sketch_hash(Path(prof["sketch"]), upgrade_fqbn(prof.get("fqbn")), cli_version(cli))
    return current != prof.get("build_hash")


# --------------------------------------------------------------------------
# Nạp
# --------------------------------------------------------------------------
def flash_profile(cfg: dict, name: str, args: argparse.Namespace) -> int:
    prof = cfg["profiles"][name]
    board = getattr(args, "device", None)
    board_changed = False
    if board:
        if board == "__menu__":
            board = choose_board()
            if not board:
                return 1
        fqbn = resolve_board(board)
        if not fqbn:
            return 1
        old_fqbn = upgrade_fqbn(prof.get("fqbn"))
        if fqbn != old_fqbn:
            info(f"Đổi board: {old_fqbn} → {fqbn}")
            prof["fqbn"] = fqbn
            save_config(cfg)
            board_changed = True
        else:
            info(f"Board: {fqbn}")

    port = args.port or auto_port()
    if not port:
        err("Không tìm thấy cổng serial nào. Cắm ESP32-C6 rồi thử lại.")
        return 1
    if args.port is None:
        info(f"Tự chọn cổng: {port}")

    holders = port_holders(port)
    if holders:
        detail = "; ".join(f"PID {pid}: {cmd[:90]}" for pid, cmd in holders)
        warn(f"Cổng {port} đang bị giữ: {detail}")
        warn("Tắt serial monitor hoặc website (dartc-website stop) rồi nạp lại.")
        return 1

    if getattr(args, "edit", False):
        rc = open_editor(prof["sketch"])
        if rc != 0:
            warn(f"Editor thoát với mã {rc}; huỷ nạp.")
            return rc
        # Đọc lại cấu hình/phòng khi editor hoặc tool khác vừa thay đổi.
        cfg = load_config()
        prof = cfg["profiles"][name]

    if board_changed and args.no_build:
        warn("Board vừa đổi; bỏ qua --no-build và build lại.")
        args.no_build = False

    if args.no_build:
        if needs_rebuild(cfg, name):
            warn("Sketch đã thay đổi nhưng đang dùng --no-build; nạp .bin cũ.")
        prof = build_profile(cfg, name, force=False) if not prof.get("bin") else prof
    else:
        prof = build_profile(cfg, name, force=args.force_build)

    binp = Path(prof.get("bin") or "")
    if not binp.is_file():
        err("Không có .bin để nạp. Chạy build trước.")
        return 1

    baud = args.baud or prof.get("flash_baud") or DEFAULT_FLASH_BAUD
    esptool = find_esptool()
    flash_opts, flash_pairs = load_flash_args(name)
    if esptool and flash_pairs:
        # Nạp từng phần theo đúng offset Arduino tạo ra (bootloader, partitions,
        # boot_app0, app). Cách này không ghi đè vùng NVS nên giữ cấu hình/WiFi.
        cmd = [
            esptool,
            "-p", port,
            "-b", str(baud),
            "--before", "default-reset",
            "--after", "hard-reset",
            "write-flash",
        ]
        if args.erase:
            cmd.append("--erase-all")
        cmd.append("-z")
        cmd += flash_opts
        for addr, fpath in flash_pairs:
            cmd += [addr, fpath]
    elif binp.name.endswith(".merged.bin") and esptool:
        warn("Không thấy flash_args; nạp .merged.bin (sẽ ghi đè cả vùng NVS).")
        cmd = [
            esptool,
            "-p", port,
            "-b", str(baud),
            "--before", "default-reset",
            "--after", "hard-reset",
            "write-flash",
        ]
        if args.erase:
            cmd.append("--erase-all")
        cmd += ["0x0", str(binp)]
    else:
        cli = find_arduino_cli()
        if not cli:
            err("Không có esptool/arduino-cli để nạp.")
            return 1
        cmd = [
            cli, "upload",
            "-p", port,
            "-b", prof.get("fqbn") or DEFAULT_FQBN,
            "--input-dir", str(out_dir(name)),
        ]

    info(f"Nạp '{name}' qua {port} @ {baud}…")
    if args.dry_run:
        print("  " + " ".join(shlex.quote(x) for x in cmd))
        return 0
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        err("Nạp thất bại.")
        return rc
    prof["last_flash_at"] = time.time()
    prof["last_port"] = port
    save_config(cfg)
    ok(f"Đã nạp '{name}' thành công.")
    return 0


# --------------------------------------------------------------------------
# Menu
# --------------------------------------------------------------------------
def choose_profile(cfg: dict, prompt: str = "Chọn code để nạp") -> str | None:
    names = list(cfg["profiles"].keys())
    if not names:
        err("Chưa có profile nào. Thêm bằng: dartc-arduinoesp32sendbin add <tên> <sketch>")
        return None
    if len(names) == 1:
        return names[0]
    default = cfg.get("default")
    if not sys.stdin.isatty():
        err("Có nhiều profile; hãy truyền tên. Danh sách: " + ", ".join(names))
        return None
    print(f"\n{prompt}:")
    for i, n in enumerate(names, 1):
        mark = "*" if n == default else " "
        print(f" {mark}{i}) {n}")
    default_idx = names.index(default) + 1 if default in names else 1
    try:
        ans = input(f"Chọn [1-{len(names)}] (Enter={default_idx}, q=thoát): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if ans.lower() in ("q", "quit", "exit"):
        return None
    if ans == "":
        return names[default_idx - 1]
    if ans.isdigit() and 1 <= int(ans) <= len(names):
        return names[int(ans) - 1]
    err("Lựa chọn không hợp lệ.")
    return None


def choose_board(prompt: str = "Chọn board để nạp") -> str | None:
    """Menu chọn board (esp32c6, esp32c3, wroom, esp32s3)."""
    if not sys.stdin.isatty():
        err("Không có terminal để chọn board; dùng -d <board>.")
        return None
    print(f"\n{prompt}:")
    for i, key in enumerate(BOARD_ORDER, 1):
        print(f"  {i}) {key:<8} {BOARDS[key][1]}")
    try:
        ans = input(f"Chọn [1-{len(BOARD_ORDER)}] (Enter=1, q=thoát): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if ans.lower() in ("q", "quit", "exit"):
        return None
    if ans == "":
        return BOARD_ORDER[0]
    if ans.isdigit() and 1 <= int(ans) <= len(BOARD_ORDER):
        return BOARD_ORDER[int(ans) - 1]
    # Cho phép gõ thẳng tên board.
    if ans.lower() in BOARDS:
        return ans.lower()
    err("Lựa chọn không hợp lệ.")
    return None


def pick_name(cfg: dict, given: str | None, prompt: str) -> str | None:
    """Chọn tên: ưu tiên tham số, rồi menu khi có nhiều profile."""
    if given:
        return given
    names = list(cfg["profiles"].keys())
    if not names:
        err("Chưa có profile nào. Thêm bằng: dartc-arduinoesp32sendbin add <tên> <sketch>")
        return None
    if len(names) == 1:
        return names[0]
    if sys.stdin.isatty():
        return choose_profile(cfg, prompt)
    return cfg.get("default") or names[0]


def choose_sketch() -> Path | None:
    sketches = discover_sketches()
    if not sketches:
        return None
    if not sys.stdin.isatty():
        return None
    print("\nSketch tìm thấy:")
    for i, p in enumerate(sketches, 1):
        print(f"  {i}) {p}")
    try:
        ans = input(f"Chọn sketch [1-{len(sketches)}] (q=thoát): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if ans.lower() in ("q", "quit", "exit"):
        return None
    if ans.isdigit() and 1 <= int(ans) <= len(sketches):
        return sketches[int(ans) - 1]
    return None


# --------------------------------------------------------------------------
# Lệnh
# --------------------------------------------------------------------------
def cmd_list(cfg: dict, args: argparse.Namespace) -> int:
    profiles = cfg["profiles"]
    if not profiles:
        info("Chưa có profile nào. Thêm bằng: dartc-arduinoesp32sendbin add <tên> <sketch>")
        return 0
    if args.json:
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
        return 0
    print(f"{'TÊN':<20} {'TRẠNG THÁI':<12} {'.BIN':<10} {'BUILD LÚC':<20} SKETCH")
    for name, prof in profiles.items():
        binp = Path(prof.get("bin") or "")
        has_bin = binp.is_file()
        status = "mặc định" if cfg.get("default") == name else ""
        if args.check and profiles:
            if not has_bin:
                status = "chưa build"
            elif needs_rebuild(cfg, name):
                status = "cần build lại"
            else:
                status = "ok"
        bin_info = human_size(prof["bin_size"]) if has_bin and prof.get("bin_size") else ("có" if has_bin else "—")
        print(
            f"{name:<20} {status:<12} {bin_info:<10} "
            f"{human_time(prof.get('built_at')):<20} {prof.get('sketch', '')}"
        )
    return 0


def cmd_add(cfg: dict, args: argparse.Namespace) -> int:
    name = args.name
    if not valid_name(name):
        err("Tên không hợp lệ (không được rỗng, chứa / \\ hoặc bắt đầu bằng dấu chấm).")
        return 1
    if name in cfg["profiles"] and not args.force:
        err(f"Profile '{name}' đã tồn tại. Dùng --force để ghi đè.")
        return 1
    raw = args.sketch
    if not raw:
        picked = choose_sketch()
        if not picked:
            err("Chưa chọn sketch. Ví dụ: add blink ~/Arduino/Blink")
            return 1
        raw = str(picked)
    sketch = resolve_sketch(raw)
    cfg["profiles"][name] = {
        "sketch": str(sketch),
        "fqbn": upgrade_fqbn(args.fqbn),
        "flash_baud": args.flash_baud or DEFAULT_FLASH_BAUD,
        "created": time.time(),
    }
    if not cfg.get("default"):
        cfg["default"] = name
    save_config(cfg)
    ok(f"Đã thêm '{name}' → {sketch}")
    if args.build:
        build_profile(cfg, name, force=args.force_build)
    if getattr(args, "edit", False):
        open_editor(sketch)
    return 0


def cmd_remove(cfg: dict, args: argparse.Namespace) -> int:
    name = args.name
    if name not in cfg["profiles"]:
        err(f"Không có profile '{name}'.")
        return 1
    del cfg["profiles"][name]
    if cfg.get("default") == name:
        cfg["default"] = next(iter(cfg["profiles"]), None)
    save_config(cfg)
    shutil.rmtree(cache_root() / name, ignore_errors=True)
    ok(f"Đã xoá '{name}'.")
    return 0


def cmd_rename(cfg: dict, args: argparse.Namespace) -> int:
    old, new = args.old, args.new
    if old not in cfg["profiles"]:
        err(f"Không có profile '{old}'.")
        return 1
    if not valid_name(new):
        err("Tên mới không hợp lệ.")
        return 1
    if new in cfg["profiles"]:
        err(f"Profile '{new}' đã tồn tại.")
        return 1
    prof = cfg["profiles"].pop(old)
    prof["bin"] = None
    prof["build_hash"] = None
    cfg["profiles"][new] = prof
    if cfg.get("default") == old:
        cfg["default"] = new
    old_cache = cache_root() / old
    new_cache = cache_root() / new
    if old_cache.is_dir():
        new_cache.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_cache), str(new_cache))
        prof = cfg["profiles"][new]
        binp = find_bin(new)
        if binp:
            prof["bin"] = str(binp)
    save_config(cfg)
    ok(f"Đã đổi tên '{old}' → '{new}'.")
    return 0


def cmd_use(cfg: dict, args: argparse.Namespace) -> int:
    name = args.name
    if name not in cfg["profiles"]:
        err(f"Không có profile '{name}'.")
        return 1
    cfg["default"] = name
    save_config(cfg)
    ok(f"Profile mặc định: '{name}'.")
    return 0


def cmd_build(cfg: dict, args: argparse.Namespace) -> int:
    if args.all:
        if not cfg["profiles"]:
            err("Chưa có profile nào.")
            return 1
        for name in list(cfg["profiles"]):
            build_profile(cfg, name, force=args.force)
        return 0
    name = pick_name(cfg, args.name, "Chọn code để build")
    if not name:
        return 1
    build_profile(cfg, name, force=args.force)
    return 0


def cmd_edit(cfg: dict, args: argparse.Namespace) -> int:
    name = pick_name(cfg, args.name, "Chọn code để mở")
    if not name:
        return 1
    prof = cfg["profiles"].get(name)
    if not prof:
        err(f"Không có profile '{name}'.")
        return 1
    open_editor(prof["sketch"], replace=True)
    return 0


def cmd_flash(cfg: dict, args: argparse.Namespace) -> int:
    if not cfg["profiles"]:
        err("Chưa có profile nào. Thêm bằng: dartc-arduinoesp32sendbin add <tên> <sketch>")
        return 1
    # Cho phép gõ `flash -d c6wifi`: argparse coi c6wifi là giá trị của -d.
    # Nếu nó là tên profile và chưa có tên, hiểu là tên rồi mở menu thiết bị.
    dev = getattr(args, "device", None)
    if (
        args.name is None
        and dev
        and dev != "__menu__"
        and dev.strip().lower() not in BOARDS
        and dev in cfg["profiles"]
    ):
        args.name = dev
        args.device = "__menu__"
    name = pick_name(cfg, args.name, "Chọn code để nạp")
    if not name:
        return 1
    if name not in cfg["profiles"]:
        err(f"Không có profile '{name}'.")
        return 1
    return flash_profile(cfg, name, args)


def cmd_info(cfg: dict, args: argparse.Namespace) -> int:
    name = pick_name(cfg, args.name, "Chọn code để xem")
    if not name:
        return 1
    prof = cfg["profiles"].get(name)
    if not prof:
        err(f"Không có profile '{name}'.")
        return 1
    binp = Path(prof.get("bin") or "")
    changed = needs_rebuild(cfg, name)
    rows = [
        ("Tên", name),
        ("Sketch", prof.get("sketch")),
        ("FQBN", prof.get("fqbn")),
        ("Baud nạp", prof.get("flash_baud")),
        ("File .bin", str(binp) if prof.get("bin") else "—"),
        ("Kích thước", human_size(prof["bin_size"]) if prof.get("bin_size") else "—"),
        ("Build lúc", human_time(prof.get("built_at"))),
        ("Build mất", f"{prof.get('build_seconds')}s" if prof.get("build_seconds") else "—"),
        ("Hash build", (prof.get("build_hash") or "—")[:16]),
        ("Trạng thái", "cần build lại" if changed else "ok"),
        ("Nạp lần cuối", human_time(prof.get("last_flash_at"))),
        ("Cổng lần cuối", prof.get("last_port") or "—"),
    ]
    width = max(len(k) for k, _ in rows)
    for k, v in rows:
        print(f"  {k:<{width}}  {v if v is not None else '—'}")
    return 0


def cmd_clean(cfg: dict, args: argparse.Namespace) -> int:
    if args.all:
        shutil.rmtree(cache_root(), ignore_errors=True)
        for prof in cfg["profiles"].values():
            prof["bin"] = None
            prof["build_hash"] = None
            prof["bin_size"] = None
            prof["built_at"] = None
        save_config(cfg)
        ok("Đã xoá toàn bộ cache build.")
        return 0
    name = args.name or cfg.get("default")
    if not name or name not in cfg["profiles"]:
        err("Cần tên profile (hoặc --all).")
        return 1
    shutil.rmtree(cache_root() / name, ignore_errors=True)
    prof = cfg["profiles"][name]
    prof["bin"] = None
    prof["build_hash"] = None
    prof["bin_size"] = None
    prof["built_at"] = None
    save_config(cfg)
    ok(f"Đã xoá cache của '{name}'.")
    return 0


def cmd_ports(cfg: dict, args: argparse.Namespace) -> int:
    ports = list_ports()
    if not ports:
        info("Không tìm thấy cổng serial nào (/dev/ttyACM*, /dev/ttyUSB*).")
        return 1
    auto = auto_port()
    print("Cổng serial đang có:")
    for path, real in ports:
        mark = "*" if path == auto else " "
        print(f" {mark} {port_label(path, real)}")
    print("   (* = cổng tự chọn)")
    return 0


def cmd_serial(cfg: dict, args: argparse.Namespace) -> int:
    tool = find_readserial()
    if not tool:
        err("Không tìm thấy dartc-readserial trong PATH hoặc ~/.local/bin.")
        return 1
    os.execv(tool, [tool] + args.args)


def cmd_doctor(cfg: dict, args: argparse.Namespace) -> int:
    cli = find_arduino_cli()
    esp = find_esptool()
    ser = find_readserial()
    print(f"{PROG}")
    print(f"  Thư mục dữ liệu : {state_dir()}")
    print(f"  File cấu hình   : {config_path()}")
    print(f"  arduino-cli     : {cli or 'KHÔNG THẤY'}" + (f"  (v{cli_version(cli)})" if cli else ""))
    print(f"  esptool         : {esp or 'KHÔNG THẤY'}")
    print(f"  dartc-readserial: {ser or 'KHÔNG THẤY'}")
    print(f"  FQBN mặc định   : {DEFAULT_FQBN}  (CDC On Boot: bật)")
    print(f"  Số profile      : {len(cfg['profiles'])}  (mặc định: {cfg.get('default') or '—'})")
    ports = list_ports()
    if ports:
        print("  Cổng serial     :")
        for path, real in ports:
            print(f"    - {port_label(path, real)}")
    else:
        print("  Cổng serial     : không có")
    return 0 if cli and esp else 1


# --------------------------------------------------------------------------
# argparse
# --------------------------------------------------------------------------
def add_flash_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("name", nargs="?", help="tên profile (bỏ trống để chọn menu)")
    p.add_argument("-p", "--port", help="cổng serial (mặc định: tự tìm ESP32)")
    p.add_argument("-d", "--device", nargs="?", const="__menu__", metavar="BOARD",
                   help="chọn board: esp32c6, c3, wroom, esp32s3… (bỏ trống để mở menu)")
    p.add_argument("-b", "--baud", type=int, help=f"baud khi nạp (mặc định {DEFAULT_FLASH_BAUD})")
    p.add_argument("--no-build", action="store_true", help="không build lại dù sketch đã đổi")
    p.add_argument("--force-build", action="store_true", help="build lại dù không có thay đổi")
    p.add_argument("--erase", action="store_true", help="xoá toàn bộ flash trước khi nạp")
    p.add_argument("--dry-run", action="store_true", help="chỉ in lệnh nạp, không chạy")
    p.add_argument("-e", "--edit", action="store_true", help="mở sketch bằng LazyVim/nvim trước khi nạp")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=PROG,
        description="Build sketch .ino một lần, nạp .bin cho ESP32-C6 những lần sau.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Ví dụ:
  %(prog)s add blink ~/Arduino/Blink
  %(prog)s flash blink
  %(prog)s flash blink --edit    # mở LazyVim, thoát thì build lại nếu đổi rồi nạp
  %(prog)s edit blink            # chỉ mở code bằng LazyVim
  %(prog)s flash                 # chọn bằng menu
  %(prog)s serial -p /dev/ttyACM0 -b 115200
  %(prog)s list --check
""" % {"prog": PROG},
    )
    ap.add_argument("-v", "--version", action="version", version=f"%(prog)s 1.0")
    sub = ap.add_subparsers(dest="cmd", metavar="<lệnh>")

    p = sub.add_parser("add", aliases=["them"], help="thêm sketch và đặt tên")
    p.add_argument("name", help="tên profile")
    p.add_argument("sketch", nargs="?", help="đường dẫn thư mục sketch hoặc file .ino")
    p.add_argument("--fqbn", help=f"FQBN (mặc định {DEFAULT_FQBN})")
    p.add_argument("--flash-baud", type=int, help=f"baud khi nạp (mặc định {DEFAULT_FLASH_BAUD})")
    p.add_argument("--build", action="store_true", help="build ngay sau khi thêm")
    p.add_argument("--force-build", action="store_true", help="build lại từ đầu")
    p.add_argument("--force", action="store_true", help="ghi đè profile đã có")
    p.add_argument("-e", "--edit", action="store_true", help="mở sketch bằng LazyVim/nvim sau khi thêm")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", aliases=["ls"], help="liệt kê profile")
    p.add_argument("--json", action="store_true", help="xuất JSON")
    p.add_argument("--check", action="store_true", help="kiểm tra .bin có cần build lại không")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("remove", aliases=["rm"], help="xoá profile và cache")
    p.add_argument("name")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("rename", aliases=["mv"], help="đổi tên profile")
    p.add_argument("old")
    p.add_argument("new")
    p.set_defaults(func=cmd_rename)

    p = sub.add_parser("use", help="đặt profile mặc định")
    p.add_argument("name")
    p.set_defaults(func=cmd_use)

    p = sub.add_parser("build", help="build ra .bin (dùng cache nếu không đổi)")
    p.add_argument("name", nargs="?")
    p.add_argument("--force", action="store_true", help="build lại từ đầu")
    p.add_argument("--all", action="store_true", help="build tất cả profile")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("flash", aliases=["send", "nap"], help="build nếu cần rồi nạp")
    add_flash_args(p)
    p.set_defaults(func=cmd_flash)

    p = sub.add_parser("info", help="xem chi tiết một profile")
    p.add_argument("name", nargs="?")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("edit", aliases=["open", "code", "vim"], help="mở sketch bằng LazyVim/nvim")
    p.add_argument("name", nargs="?", help="tên profile (bỏ trống để chọn menu)")
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("clean", help="xoá cache build")
    p.add_argument("name", nargs="?")
    p.add_argument("--all", action="store_true", help="xoá toàn bộ cache")
    p.set_defaults(func=cmd_clean)

    p = sub.add_parser("ports", aliases=["list-ports"], help="liệt kê cổng serial")
    p.set_defaults(func=cmd_ports)

    p = sub.add_parser("serial", aliases=["monitor", "dartc-serial"], help="mở dartc-readserial (subcommand của tool cũ)")
    p.add_argument("args", nargs=argparse.REMAINDER, help="tham số chuyển cho dartc-readserial")
    p.set_defaults(func=cmd_serial)

    p = sub.add_parser("doctor", help="kiểm tra toolchain và cổng")
    p.set_defaults(func=cmd_doctor)

    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Chuyển thẳng mọi tham số của `serial` cho dartc-readserial, kể cả cờ -x.
    if argv and argv[0] in ("serial", "monitor", "dartc-serial"):
        return cmd_serial(load_config(), argparse.Namespace(args=argv[1:]))
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "cmd", None):
        ap.print_help()
        return 0
    cfg = load_config()
    return args.func(cfg, args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nĐã huỷ.", file=sys.stderr)
        sys.exit(130)
    except SystemExit:
        raise
    except BrokenPipeError:
        sys.exit(0)
