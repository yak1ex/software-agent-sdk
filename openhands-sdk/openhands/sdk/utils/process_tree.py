"""Win32 Job Object guard for reaping an entire spawned subprocess tree.

``Popen.terminate()`` / ``.kill()`` map to ``TerminateProcess`` on Windows, which
acts on a single PID. Descendant processes spawned by wrapper shells or Node
launchers (e.g. ``cmd.exe`` -> ``node.exe`` -> ``codex-acp`` / ``codex``)
outlive single-PID termination and keep holding file handles and locks.

Assigning the subprocess to a Windows Job Object configured with
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` ensures all descendants belong to the
job and are torn down together — both explicitly on :meth:`ProcessTreeGuard.close`
and automatically by the OS if the parent process crashes.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import time
from typing import Any

from openhands.sdk.logger import get_logger


logger = get_logger(__name__)

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_ERROR_MORE_DATA = 234
_MAX_JOB_PIDS = 1024
_TH32CS_SNAPPROCESS = 0x00000002


if sys.platform == "win32":
    from ctypes import wintypes

    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _JOBOBJECT_BASIC_PROCESS_ID_LIST(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            ("NumberOfAssignedProcesses", wintypes.DWORD),
            ("NumberOfProcessIdsInList", wintypes.DWORD),
            ("ProcessIdList", ctypes.c_size_t * _MAX_JOB_PIDS),
        ]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESSENTRY32W),
    ]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESSENTRY32W),
    ]
    _kernel32.Process32NextW.restype = wintypes.BOOL


def _snapshot_children() -> dict[int, list[int]]:
    """Return ``ppid -> [child_pid, ...]`` via a Toolhelp32 process snapshot."""
    if sys.platform != "win32":
        return {}
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == _INVALID_HANDLE_VALUE or not snap:
        return {}
    children: dict[int, list[int]] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            children.setdefault(int(entry.th32ParentProcessID), []).append(
                int(entry.th32ProcessID)
            )
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snap)
    return children


def _descendant_pids(
    root_pids: list[int], children_map: dict[int, list[int]] | None = None
) -> list[int]:
    """Return descendant PIDs reachable from *root_pids*."""
    if sys.platform != "win32":
        return []
    children = _snapshot_children() if children_map is None else children_map
    result: list[int] = []
    seen = set(root_pids)
    stack = list(root_pids)
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child not in seen and child > 0:
                seen.add(child)
                result.append(child)
                stack.append(child)
    return result


def _query_job_pids(handle: int) -> tuple[list[int], bool]:
    """Return ``(pids, truncated)`` for processes currently in *handle*."""
    if sys.platform != "win32":
        return [], False
    info = _JOBOBJECT_BASIC_PROCESS_ID_LIST()
    ok = _kernel32.QueryInformationJobObject(
        handle,
        _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
        ctypes.byref(info),
        ctypes.sizeof(info),
        None,
    )
    if ok:
        count = min(int(info.NumberOfProcessIdsInList), _MAX_JOB_PIDS)
        return [int(info.ProcessIdList[i]) for i in range(count)], (
            int(info.NumberOfAssignedProcesses) > count
        )
    if ctypes.get_last_error() == _ERROR_MORE_DATA:
        count = min(int(info.NumberOfProcessIdsInList), _MAX_JOB_PIDS)
        return [int(info.ProcessIdList[i]) for i in range(count)], True
    return [], False


class ProcessTreeGuard:
    """Owns a Windows Job Object holding one process and its descendants.

    Construct via :meth:`for_process` or :meth:`for_subprocess`. :meth:`close`
    is best-effort and idempotent: it terminates every process in the job (plus
    any pre-existing descendant that escaped job assignment, e.g. inside a
    launcher's own sub-job), waits on their process handles so kernel-held file
    locks are released before returning, and closes all handles.
    """

    __slots__ = ("_handle", "_extra_handles")

    def __init__(
        self, handle: int, extra_handles: list[tuple[int, int]] | None = None
    ) -> None:
        self._handle = handle
        self._extra_handles: list[tuple[int, int]] = extra_handles or []

    @classmethod
    def for_process(cls, pid: int | None) -> ProcessTreeGuard | None:
        """Create a kill-on-close job and assign *pid* to it.

        Returns ``None`` on non-Windows platforms, for invalid PIDs, or when any
        Win32 setup step fails.
        """
        if (
            sys.platform != "win32"
            or not isinstance(pid, int)
            or isinstance(pid, bool)
            or pid <= 0
        ):
            return None

        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            logger.debug(
                "CreateJobObjectW failed (err=%s); process tree will not be "
                "reaped as a group",
                ctypes.get_last_error(),
            )
            return None

        extra_handles: list[tuple[int, int]] = []
        try:
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _kernel32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                logger.debug(
                    "SetInformationJobObject failed (err=%s)",
                    ctypes.get_last_error(),
                )
                _kernel32.CloseHandle(job)
                return None

            proc_handle = _kernel32.OpenProcess(
                _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid
            )
            if not proc_handle:
                logger.debug(
                    "OpenProcess(pid=%s) failed (err=%s)",
                    pid,
                    ctypes.get_last_error(),
                )
                _kernel32.CloseHandle(job)
                return None

            try:
                if not _kernel32.AssignProcessToJobObject(job, proc_handle):
                    logger.debug(
                        "AssignProcessToJobObject(pid=%s) failed (err=%s)",
                        pid,
                        ctypes.get_last_error(),
                    )
                    _kernel32.CloseHandle(job)
                    return None
            finally:
                _kernel32.CloseHandle(proc_handle)

            # Capture any descendants spawned between CreateProcess and
            # AssignProcessToJobObject (e.g. cmd.exe / venvlauncher wrappers).
            # If a launcher placed a descendant in its own sibling sub-job,
            # AssignProcessToJobObject fails with ERROR_ACCESS_DENIED; keep a
            # handle on that descendant so close() can still reap its subtree
            # without risking PID reuse.
            seen_pids: set[int] = {pid}
            for _ in range(4):
                in_job, _ = _query_job_pids(int(job))
                seen_pids.update(in_job)
                candidates = [
                    dpid for dpid in _descendant_pids([pid]) if dpid not in seen_pids
                ]
                if not candidates:
                    break
                for dpid in candidates:
                    seen_pids.add(dpid)
                    desc_handle = _kernel32.OpenProcess(
                        _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _SYNCHRONIZE,
                        False,
                        dpid,
                    )
                    if not desc_handle:
                        continue
                    if _kernel32.AssignProcessToJobObject(job, desc_handle):
                        _kernel32.CloseHandle(desc_handle)
                    else:
                        extra_handles.append((dpid, int(desc_handle)))
        except Exception as exc:
            logger.debug("Job object setup failed for pid=%s: %s", pid, exc)
            for _dpid, desc_handle in extra_handles:
                try:
                    _kernel32.CloseHandle(desc_handle)
                except Exception:
                    pass
            try:
                _kernel32.CloseHandle(job)
            except Exception:
                pass
            return None

        logger.debug("Assigned pid=%s to job object for tree teardown", pid)
        return cls(int(job), extra_handles=extra_handles)

    @classmethod
    def for_subprocess(cls, process: Any) -> ProcessTreeGuard | None:
        """Create a guard for a real ``asyncio.subprocess.Process``."""
        if type(process) is not asyncio.subprocess.Process:
            return None
        return cls.for_process(process.pid)

    def close(self, *, timeout: float = 5.0) -> None:
        """Terminate all processes in the job, wait for exit, and close handle."""
        handle, self._handle = self._handle, 0
        extra_handles, self._extra_handles = self._extra_handles, []
        if (not handle and not extra_handles) or sys.platform != "win32":
            return

        try:
            deadline = time.monotonic() + max(0.0, timeout)
            seen_extra_pids = {pid for pid, _ in extra_handles}
            while True:
                job_pids, _truncated = (
                    _query_job_pids(handle) if handle else ([], False)
                )
                proc_handles: list[int] = []
                for pid in job_pids:
                    if pid <= 0:
                        continue
                    proc_handle = _kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
                    if proc_handle:
                        proc_handles.append(int(proc_handle))

                # Collect live descendants of any un-assignable launcher children.
                extra_desc_handles: list[int] = []
                if seen_extra_pids:
                    for dpid in _descendant_pids(list(seen_extra_pids)):
                        if dpid in seen_extra_pids:
                            continue
                        desc_handle = _kernel32.OpenProcess(
                            _PROCESS_TERMINATE | _SYNCHRONIZE, False, dpid
                        )
                        if desc_handle:
                            extra_desc_handles.append(int(desc_handle))
                            seen_extra_pids.add(dpid)

                try:
                    if handle and not _kernel32.TerminateJobObject(handle, 1):
                        logger.debug(
                            "TerminateJobObject failed (err=%s)",
                            ctypes.get_last_error(),
                        )
                    for _pid, extra_handle in extra_handles:
                        if (
                            _kernel32.WaitForSingleObject(extra_handle, 0)
                            != _WAIT_OBJECT_0
                        ):
                            _kernel32.TerminateProcess(extra_handle, 1)
                    for desc_handle in extra_desc_handles:
                        if (
                            _kernel32.WaitForSingleObject(desc_handle, 0)
                            != _WAIT_OBJECT_0
                        ):
                            _kernel32.TerminateProcess(desc_handle, 1)

                    for wait_handle in (
                        *proc_handles,
                        *(eh for _, eh in extra_handles),
                        *extra_desc_handles,
                    ):
                        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                        _kernel32.WaitForSingleObject(wait_handle, remaining_ms)
                finally:
                    for proc_handle in (*proc_handles, *extra_desc_handles):
                        _kernel32.CloseHandle(proc_handle)

                remaining_pids, remaining_truncated = (
                    _query_job_pids(handle) if handle else ([], False)
                )
                more_extra = [
                    dpid
                    for dpid in _descendant_pids(list(seen_extra_pids))
                    if dpid not in seen_extra_pids
                ]
                if not remaining_pids and not remaining_truncated and not more_extra:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.02, remaining))
        except Exception as exc:
            logger.debug("Closing job object failed: %s", exc)
        finally:
            for _pid, extra_handle in extra_handles:
                try:
                    _kernel32.CloseHandle(extra_handle)
                except Exception:
                    pass
            if handle:
                try:
                    _kernel32.CloseHandle(handle)
                except Exception as exc:
                    logger.debug("CloseHandle on job object failed: %s", exc)

    def __del__(self) -> None:
        try:
            self.close(timeout=0.0)
        except Exception:
            pass
