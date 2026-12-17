"""An emulator keeps its memory on this computer, and hands it back once its phone has long dozed (app/gateway/memory.py)."""

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes

import pytest
from app.gateway import emulator_frames, memory


@pytest.fixture
def discovery(tmp_path, monkeypatch):
    monkeypatch.setattr(emulator_frames, "_discovery_dirs", lambda: [tmp_path])
    return tmp_path


def test_emulator_pids_come_from_the_discovery_file_names(discovery):
    (discovery / "pid_24744.ini").write_text("port.serial=5570\ngrpc.port=8570\ngrpc.token=t\n")
    (discovery / "pid_1200.ini").write_text("port.serial=5570\n")  # left by one that crashed
    (discovery / "pid_999.ini").write_text("port.serial=5600\n")
    (discovery / "pid_x.ini").write_text("port.serial=5570\n")
    assert sorted(emulator_frames.emulator_pids("emulator-5570")) == [1200, 24744]
    assert emulator_frames.emulator_pids("emulator-5590") == []
    assert emulator_frames.discover("emulator-5570") == (8570, "t")


async def test_nothing_to_trim_without_a_running_emulator(discovery):
    assert await memory.trim("emulator-5570") is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_a_process_that_is_no_emulator_is_left_alone():
    # A stale discovery file's process id may now belong to anything: only qemu is trimmed.
    assert memory._trim_process(os.getpid()) is None
    assert memory._trim_process(0x7FFFFFF0) is None  # gone


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
async def test_an_emulator_started_at_a_low_priority_gets_a_normal_one(discovery, monkeypatch):
    """Task Scheduler starts its tasks low, and the emulator inherits it: Windows then takes its memory first."""
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE,
                             creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        (discovery / f"pid_{child.pid}.ini").write_text("port.serial=5570\n")
        assert await memory.keep("emulator-5570") is False  # it is no emulator: left alone
        monkeypatch.setattr(memory, "_is_emulator", lambda kernel32, handle: True)

        def priorities(memory_priority=None):
            with memory._emulator(child.pid, memory.PROCESS_SET_INFORMATION) as (kernel32, handle):
                value = wintypes.DWORD(memory_priority or 0)
                ask = kernel32.SetProcessInformation if memory_priority else kernel32.GetProcessInformation
                assert ask(handle, memory.PROCESS_MEMORY_PRIORITY, ctypes.byref(value), ctypes.sizeof(value))
                return kernel32.GetPriorityClass(handle), value.value

        assert priorities(2) == (subprocess.BELOW_NORMAL_PRIORITY_CLASS, 2)
        assert await memory.keep("emulator-5570") is True
        assert priorities() == (subprocess.NORMAL_PRIORITY_CLASS, 5)
        assert await memory.keep("emulator-5570") is False  # nothing left to raise
    finally:
        child.communicate(b"\n")


@pytest.mark.skipif(sys.platform == "win32", reason="the other platforms")
async def test_does_nothing_off_windows(discovery):
    (discovery / f"pid_{os.getpid()}.ini").write_text("port.serial=5570\n")
    assert await memory.keep("emulator-5570") is False
    assert await memory.trim("emulator-5570") is False
