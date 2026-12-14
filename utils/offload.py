"""Run heavy CPU work (building / re-formatting big export files) outside the
web process (2026-12-14).

The app runs one worker (see Dockerfile), so a 20-second Excel build on the
event loop froze every user and the topbar badge showed OFFLINE. A thread
alone is not enough: openpyxl and the XML writers hold Python's GIL, and a
test showed /health still waiting up to 6 s. A separate Python process has
its own GIL, so the app keeps answering while the file is built.

    data = await run_cpu("normalize_export", kind, raw)

The child is a fresh `python -m utils.offload` (not multiprocessing, whose
"spawn" re-imports whatever script started the app). Only the functions in
_JOBS can run. Arguments and result go through stdin / stdout with pickle,
between this app and its own child only. Small jobs (under SMALL_BYTES) run
in a thread instead, where starting a process would cost more than it saves.
If the child fails for any reason the job runs in a thread, so a download
never fails because of this.
"""
import asyncio
import logging
import os
import pickle
import sys

SMALL_BYTES = 1_000_000
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_log = logging.getLogger("oxypc.errors")


def _jobs():
    from utils.export_format import normalize_export
    from utils.xlsx_fast import build_xlsx
    return {"normalize_export": normalize_export, "build_xlsx": build_xlsx}


def _size(args) -> int:
    n = 0
    for a in args:
        if isinstance(a, (bytes, bytearray, str)):
            n += len(a)
        elif isinstance(a, list):
            n += len(a) * 200          # rough: a row of a few short cells
    return n


async def run_cpu(job: str, *args, timeout: float = 600):
    fn = _jobs()[job]
    if _size(args) < SMALL_BYTES:
        return await asyncio.to_thread(fn, *args)
    try:
        payload = await asyncio.to_thread(pickle.dumps, (job, args), pickle.HIGHEST_PROTOCOL)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "utils.offload", cwd=_ROOT,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(payload), timeout)
        if proc.returncode != 0:
            raise RuntimeError(err.decode(errors="replace")[-500:])
        return await asyncio.to_thread(pickle.loads, out)
    except Exception as exc:
        _log.error("offload %s failed (%s); running it in a thread", job, exc)
        try:
            proc.kill()
        except Exception:
            pass
        return await asyncio.to_thread(fn, *args)


if __name__ == "__main__":
    job, args = pickle.loads(sys.stdin.buffer.read())
    result = _jobs()[job](*args)
    sys.stdout.buffer.write(pickle.dumps(result, pickle.HIGHEST_PROTOCOL))
