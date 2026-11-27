"""Create the Token Radar icon and Desktop + Start Menu shortcuts (Windows).

Run once:  run.bat shortcut      (or python scripts/create_shortcut.py)
"""

from __future__ import annotations

import math
import struct
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "assets" / "token_radar.ico"


def _mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def render_png(size: int = 256) -> bytes:
    """Radar glyph: dark tile, gold rings, green sweep, three blips. Pure Python."""
    bg, ring, sweep, blip = (11, 14, 20), (245, 196, 81), (62, 207, 142), (255, 92, 92)
    c = (size - 1) / 2
    blips = [(0.45, -0.7), (-0.3, 0.35), (0.1, 0.62)]
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            dx, dy = (x - c) / c, (y - c) / c
            r = math.hypot(dx, dy)
            # rounded square mask
            corner = max(abs(dx), abs(dy))
            inside = corner < 0.97 and not (abs(dx) > 0.7 and abs(dy) > 0.7 and math.hypot(abs(dx) - 0.7, abs(dy) - 0.7) > 0.27)
            if not inside:
                row += bytes([0, 0, 0, 0])
                continue
            px = bg
            if r <= 0.82:
                for ring_r in (0.27, 0.54, 0.8):
                    d = abs(r - ring_r)
                    if d < 0.022:
                        px = _mix(px, ring, 1 - d / 0.022 * 0.35)
                ang = math.atan2(dy, dx)
                diff = (ang - (-math.pi / 4)) % (2 * math.pi)
                if diff < 1.1:  # trailing wedge behind the sweep line
                    px = _mix(px, sweep, 0.55 * (1 - diff / 1.1) * (1 - r * 0.4))
                if abs(math.sin(ang - (-math.pi / 4))) * r < 0.02 and math.cos(ang - (-math.pi / 4)) > 0:
                    px = sweep
            for bx, by in blips:
                if math.hypot(dx - bx, dy - by) < 0.075:
                    px = blip
            row += bytes([*px, 255])
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def write_icon() -> Path:
    ICON.parent.mkdir(exist_ok=True)
    png = render_png(256)
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)  # 0 = 256px
    ICON.write_bytes(header + entry + png)
    return ICON


def make_shortcut(path: Path, target: str, args: str, icon: Path) -> None:
    script = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{path}');"
        f"$s.TargetPath='{target}';$s.Arguments='{args}';$s.WorkingDirectory='{ROOT}';"
        f"$s.IconLocation='{icon}';"
        "$s.Description='Token Radar - trending tokens and smart money';$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)


def main() -> int:
    if sys.platform != "win32":
        print("Shortcuts are only created on Windows.")
        return 1
    pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        print("Run run.bat once first so the environment exists.")
        return 1
    icon = write_icon()
    home = Path.home()
    targets = [home / "Desktop" / "Token Radar.lnk"]
    start_menu = home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    if start_menu.exists():
        targets.append(start_menu / "Token Radar.lnk")
    for path in targets:
        if path.parent.exists():
            make_shortcut(path, str(pythonw), f'"{ROOT / "scripts" / "app.py"}"', icon)
            print("Created", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
