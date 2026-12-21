"""Windows primary tunnel supervisor. No SSH secrets or command lines in logs."""
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT = Path(os.environ["LOCALAPPDATA"]) / "GptWeeklyLax"
PAUSE = ROOT / "primary.paused"
LOCK = r"Local\EdgeTunnelPrimarySupervisor"
DELAYS = (5, 15, 30, 60)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateMutexW.argtypes = ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p
kernel.CreateMutexW.restype = ctypes.c_void_p
kernel.OpenMutexW.argtypes = ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p
kernel.OpenMutexW.restype = ctypes.c_void_p
kernel.CloseHandle.argtypes = (ctypes.c_void_p,)


def active(name=LOCK):
    handle = kernel.OpenMutexW(0x100000, False, name)
    if handle:
        kernel.CloseHandle(handle)
    return bool(handle)


def contain_children():
    # x64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION. The non-inherited job handle
    # lives until worker exit, including a forced termination.
    kernel.CreateJobObjectW.restype=ctypes.c_void_p
    job=ctypes.c_void_p(kernel.CreateJobObjectW(None,None))
    limits=ctypes.create_string_buffer(144)
    ctypes.c_uint32.from_buffer(limits,16).value=0x2000
    if not job or not kernel.SetInformationJobObject(job,9,ctypes.byref(limits),len(limits)) or not kernel.AssignProcessToJobObject(job,ctypes.c_void_p(-1)):
        err=ctypes.get_last_error()
        if job:
            kernel.CloseHandle(job)
        raise ctypes.WinError(err)


def recent():
    rows=[]
    for name in ("guardian","tunnel"):
        try:
            with (ROOT/(name+".log")).open("rb") as stream:
                stream.seek(max(0,stream.seek(0,2)-8192))
                rows.extend(stream.read().decode("utf-8","replace").splitlines()[-30:])
        except FileNotFoundError:
            pass
    return sorted(rows,key=lambda line:line[:19],reverse=True)[:30]


def logger(name):
    log = logging.getLogger(name)
    if not log.handlers:
        handler = RotatingFileHandler(ROOT / (name+".log"), maxBytes=512*1024,
                                      backupCount=2, encoding="utf-8", delay=True)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log


def diagnostic(err):
    frames = traceback.extract_tb(err.__traceback__, limit=10)
    stack = " > ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
    code = getattr(err, "winerror", None) or getattr(err, "errno", None)
    return f"{type(err).__name__} code={code} {stack}"


def delay(count):
    return DELAYS[min(count, len(DELAYS)-1)]


def spawn(script, *args):
    return subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")),
                             "-B", str(script), *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def supervise():
    mutex = kernel.CreateMutexW(None, False, LOCK)
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error()==183:
            return
        log = logger("guardian")
        count = 0
        while not PAUSE.exists():
            if active(r"Local\GptWeeklyLaxTunnel"):
                time.sleep(2)
                continue
            try:
                proc = spawn(Path(__file__).with_name("fronts.py"), "--worker")
                log.info("启动主隧道 pid=%d attempt=%d", proc.pid, count+1)
                start = time.monotonic()
                code = proc.wait()
                log.info("主隧道退出 pid=%d exit=%d duration=%ds", proc.pid, code, time.monotonic()-start)
                if code==23:  # Existing worker still owns the legacy mutex.
                    continue
                if time.monotonic()-start >= 120:
                    count = 0
            except OSError as exc:
                log.error("启动失败 %s", diagnostic(exc))
            if PAUSE.exists():
                break
            seconds = delay(count)
            log.warning("主隧道异常退出或启动失败，%d 秒后重试", seconds)
            count += 1
            until = time.monotonic()+seconds
            while not PAUSE.exists() and time.monotonic()<until:
                time.sleep(min(0.5, max(0,until-time.monotonic())))
        log.info("手动停止，已暂停恢复")
    finally:
        kernel.CloseHandle(mutex)


if __name__ == "__main__":
    supervise()
