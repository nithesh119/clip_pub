"""Environment check:  python -m shorts_creator.doctor  [--ffmpeg-path | --lan-urls PORT]

--ffmpeg-path   print only the full path of ffmpeg (exit 1 if not found)  - used by start.bat
--lan-urls N    print http://<LAN-IP>:N addresses to open from a phone
(no args)       full report: python, ffmpeg/ffprobe, libass support, fonts, yt-dlp, curl_cffi
"""
from __future__ import annotations

import socket
import sys

from .utils import FONTS_DIR, find_bin, load_dotenv, run, safe_console


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # no packets sent; picks the outgoing interface
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def main(argv):
    safe_console()
    load_dotenv()
    if argv[:1] == ["--ffmpeg-path"]:
        try:
            print(find_bin("ffmpeg"))
            return 0
        except RuntimeError as e:
            print(e, file=sys.stderr)
            return 1
    if argv[:1] == ["--lan-urls"]:
        port = argv[1] if len(argv) > 1 else "8000"
        for ip in lan_ips():
            print(f"http://{ip}:{port}")
        return 0
    ok = True
    print(f"python   : {sys.version.split()[0]} ({sys.executable})")
    for name in ("ffmpeg", "ffprobe"):
        try:
            p = find_bin(name)
            ver = run([p, "-version"]).stdout.splitlines()[0]
            print(f"{name:9}: {p}\n           {ver}")
        except Exception as e:
            ok = False
            print(f"{name:9}: MISSING - {e}")
    try:
        filters = run(["ffmpeg", "-hide_banner", "-filters"]).stdout
        has_ass = any(l.split()[1:2] == ["ass"] for l in filters.splitlines() if len(l.split()) > 1)
        print(f"libass   : {'ok' if has_ass else 'MISSING (need an ffmpeg build with libass, e.g. Gyan full_build)'}")
        ok &= has_ass
    except Exception:
        pass
    fonts = sorted(p.name for p in FONTS_DIR.glob("*.ttf"))
    print(f"fonts    : {', '.join(fonts) or 'MISSING'}")
    ok &= bool(fonts)
    try:
        import yt_dlp
        print(f"yt-dlp   : {yt_dlp.version.__version__}")
    except Exception:
        ok = False
        print("yt-dlp   : MISSING (pip install -r requirements.txt)")
    try:
        import curl_cffi  # noqa: F401
        print("curl_cffi: ok (browser impersonation available)")
    except Exception:
        print("curl_cffi: missing (pip install -U \"yt-dlp[default,curl-cffi]\")")
    print("phone    : " + (", ".join(f"http://{ip}:8000" for ip in lan_ips()) or "no LAN address found"))
    print("RESULT   : " + ("all good" if ok else "problems found (see above)"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
