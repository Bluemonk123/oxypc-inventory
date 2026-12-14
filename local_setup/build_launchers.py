"""Builds the two one-file launchers from their sources.

    python local_setup/build_launchers.py

  windows/OxyPC_Staging.bat     <- windows/src/menu.bat + windows/src/*.ps1 + server/*.sh
  mac/OxyPC_Staging.command     <- mac/src/launcher.sh + server/*.sh

Edit the files in src/ or server/, then run this. Never edit the built files by hand.
"""
import os
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
SERVER = ["oxypc_server_export.sh", "oxypc_server_restore.sh", "oxypc-docker-install.sh"]


def read(p: pathlib.Path) -> str:
    t = p.read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n")
    bad = sorted({c for c in t if ord(c) > 127})
    assert not bad, f"{p}: non-ASCII characters {bad} (cmd/PowerShell 5 read files as ANSI)"
    return t


def build_windows() -> pathlib.Path:
    src = HERE / "windows" / "src"
    files = {p.name: read(p) for p in sorted(src.glob("*.ps1"))}
    files.update({n: read(HERE / "server" / n) for n in SERVER})
    menu = read(src / "menu.bat").replace("__NFILES__", str(len(files)))
    parts = [menu]
    for name, body in files.items():
        for ln in body.split("\n"):
            # cmd scans the whole file for :labels and our markers
            assert not ln.startswith(":"), (name, ln)
            assert not ln.startswith("<<<OXY"), (name, ln)
        parts.append(f"<<<OXY-FILE {name}>>>\n{body}\n<<<OXY-END>>>")
    out = HERE / "windows" / "OxyPC_Staging.bat"
    out.write_bytes(("\n".join(parts) + "\n").replace("\n", "\r\n").encode("ascii"))
    return out


def build_mac() -> pathlib.Path:
    tpl = read(HERE / "mac" / "src" / "launcher.sh")
    chunks = []
    for i, n in enumerate(SERVER, 1):
        delim = f"OXY_EMBED_END_{i}"
        body = read(HERE / "server" / n)
        assert delim not in body
        chunks.append(f"  cat > \"$TMPD/{n}\" <<'{delim}'\n{body}\n{delim}")
    out = HERE / "mac" / "OxyPC_Staging.command"
    out.write_bytes((tpl.replace("__EMBED_SERVER_SCRIPTS__", "\n".join(chunks)) + "\n").encode("ascii"))
    os.chmod(out, 0o755)
    return out


if __name__ == "__main__":
    for f in (build_windows(), build_mac()):
        print("built", f.relative_to(HERE.parent), f.stat().st_size, "bytes")
