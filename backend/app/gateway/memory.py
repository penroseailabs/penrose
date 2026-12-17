"""The phone's memory on this computer: kept while the phone may be used, handed back once it has long dozed.

Kept (`keep`): Windows takes memory first from processes of low memory priority, whatever else is free, and a process
passes its priority on to what it starts. Task Scheduler gives its tasks a low one by default, so a penrose started by
a task at sign-in started its emulator with it, for as long as the phone ran. Measured on such a phone (2026-12-16, 19
GB free): from 2.6 to 1.4 GB in five minutes of rest, then up to 1900 pages a second read back from disk when it was
used. So the gateway gives the emulator normal priorities as soon as it finds the phone up.

Handed back (`trim`), only with Doze on (gateway/sleep.py, `phone_doze_seconds`):

Asleep, the emulator keeps every page it ever touched: the phone's RAM (a file-mapped ram.img that Android fills
with its file cache) and its own, about 7 GB for a 6 GB phone. Windows can take that back without stopping
anything: EmptyWorkingSet moves the emulator's pages out of its working set (written to ram.img and the pagefile,
and kept in the standby cache meanwhile), and the phone pulls back in only the pages it touches. Measured on a 4 GB
phone (2026-11-03): 5.0 GB to 30 MB in 0.5 s; asleep it creeps back to about 400 MB in a few minutes; waking it
and switching apps took no longer than without a trim. If this computer needs that memory for something else
meanwhile, the phone reads it back from disk after waking, and that is slow (measured 2026-11-20 on a 6 GB phone,
after 9.5 GB of other files had been read on this computer: the wake took 4.7 s for 0.3 s, four Gmail searches at
once 25 s for 6 s with one failing, frames of 16 s, for about half a minute; a look-up in that time got nothing
from the phone). So the gateway trims only a phone that has dozed for a good while (`phone_trim_after_seconds`,
gateway/sleep.py), not one the user may come back to in a minute.

Windows only: elsewhere both do nothing."""

import asyncio
import contextlib
import ctypes
import logging
import sys
from ctypes import wintypes
from pathlib import Path

from .emulator_frames import emulator_pids

log = logging.getLogger("gateway.memory")

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_SET_QUOTA = 0x0100
PROCESS_SET_INFORMATION = 0x0200
NORMAL_PRIORITY_CLASS = 0x20
LOWER_PRIORITY_CLASSES = (0x40, 0x4000)  # idle, below normal
PROCESS_MEMORY_PRIORITY = 0  # the kind of information Get/SetProcessInformation is asked for
MEMORY_PRIORITY_NORMAL = 5  # the highest; Task Scheduler's tasks have 2 or less


class _Counters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _working_set(psapi, handle) -> int:
    counters = _Counters(cb=ctypes.sizeof(_Counters))
    return counters.WorkingSetSize if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb) else 0


def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    for name in ("GetProcessInformation", "SetProcessInformation"):
        getattr(kernel32, name).argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    return kernel32


def _is_emulator(kernel32, handle) -> bool:
    size = wintypes.DWORD(1024)
    name = ctypes.create_unicode_buffer(size.value)
    return bool(kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
                and Path(name.value).name.lower().startswith("qemu-system"))


@contextlib.contextmanager
def _emulator(pid: int, access: int):
    """(kernel32, a handle to the process), the handle None when the process is gone or is no emulator (a discovery
    file left by one that crashed, whose process id now belongs to something else)."""
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | access, False, pid)
    try:
        yield kernel32, handle if handle and _is_emulator(kernel32, handle) else None
    finally:
        if handle:
            kernel32.CloseHandle(handle)


def _trim_process(pid: int) -> tuple[int, int] | None:
    """(working set before, after) in bytes, or None when there is no such emulator."""
    with _emulator(pid, PROCESS_SET_QUOTA) as (_, handle):
        if not handle:
            return None
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
        before = _working_set(psapi, handle)
        if not psapi.EmptyWorkingSet(handle):
            raise OSError(ctypes.get_last_error(), "EmptyWorkingSet failed")
        return before, _working_set(psapi, handle)


def _keep_process(pid: int) -> bool:
    """Give the emulator normal processor and memory priority; True when one of them was lower."""
    with _emulator(pid, PROCESS_SET_INFORMATION) as (kernel32, handle):
        if not handle:
            return False
        raised, memory = False, wintypes.DWORD()
        if kernel32.GetPriorityClass(handle) in LOWER_PRIORITY_CLASSES:
            if not kernel32.SetPriorityClass(handle, NORMAL_PRIORITY_CLASS):
                raise OSError(ctypes.get_last_error(), "SetPriorityClass failed")
            raised = True
        if (kernel32.GetProcessInformation(handle, PROCESS_MEMORY_PRIORITY, ctypes.byref(memory), ctypes.sizeof(memory))
                and memory.value < MEMORY_PRIORITY_NORMAL):
            memory.value = MEMORY_PRIORITY_NORMAL
            if not kernel32.SetProcessInformation(handle, PROCESS_MEMORY_PRIORITY, ctypes.byref(memory), ctypes.sizeof(memory)):
                raise OSError(ctypes.get_last_error(), "SetProcessInformation failed")
            raised = True
        return raised


def _keep(serial: str) -> bool:
    return any([_keep_process(pid) for pid in emulator_pids(serial)])


async def keep(serial: str) -> bool:
    """Have Windows keep the memory of the emulator with this adb serial as it keeps any other program's; True when
    its priorities had to be raised. Never raises: a phone that stays slower is no reason to fail anything."""
    if sys.platform != "win32":
        return False
    try:
        raised = await asyncio.to_thread(_keep, serial)
    except Exception as exc:
        log.warning("Could not raise %s's priority: %s", serial, exc)
        return False
    if raised:
        log.info("%s ran at a low priority, which lets Windows take its memory first: now normal", serial)
    return raised


def _trim(serial: str) -> list[tuple[int, int]]:
    return [result for pid in emulator_pids(serial) if (result := _trim_process(pid))]


async def trim(serial: str) -> bool:
    """Trim the emulator with this adb serial (emulator-5570); True when one was trimmed. Never raises: a phone
    that keeps its memory is no reason to fail anything."""
    if sys.platform != "win32":
        return False
    try:
        trimmed = await asyncio.to_thread(_trim, serial)
    except Exception as exc:
        log.warning("Could not hand %s's memory back: %s", serial, exc)
        return False
    for before, after in trimmed:
        log.info("Handed %s's memory back: %d MB to %d MB", serial, before >> 20, after >> 20)
    return bool(trimmed)
