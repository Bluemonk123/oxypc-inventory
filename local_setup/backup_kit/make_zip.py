"""Zips a backup folder for OxyPC staging (called by BACKUP_STAGING_DATA.ps1).
Files go in at the zip root; RESTORE_ON_MAC.command is stored with the Unix
'executable' bit so macOS can run it with a double-click after unzipping."""
import os, shutil, stat, sys, zipfile

src, dst = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
    for base, _dirs, files in os.walk(src):
        for name in files:
            path = os.path.join(base, name)
            arc = os.path.relpath(path, src).replace(os.sep, "/")
            info = zipfile.ZipInfo.from_file(path, arc)
            info.create_system = 3  # Unix, so the permission bits below are honoured
            mode = 0o755 if name.endswith((".command", ".sh")) else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(path, "rb") as fh, z.open(info, "w", force_zip64=True) as out:
                shutil.copyfileobj(fh, out, 1024 * 1024)
print("zip written:", dst)
