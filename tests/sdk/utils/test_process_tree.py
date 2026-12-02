"""Tests for ProcessTreeGuard."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from unittest.mock import MagicMock

import pytest

from openhands.sdk.utils.process_tree import ProcessTreeGuard


class TestProcessTreeGuardContract:
    def test_returns_none_off_windows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        assert ProcessTreeGuard.for_process(1234) is None

    @pytest.mark.parametrize("pid", [None, 0, -1, True, False])
    def test_returns_none_for_invalid_pids(self, pid: int | bool | None) -> None:
        assert ProcessTreeGuard.for_process(pid) is None

    def test_for_subprocess_ignores_mock_process(self) -> None:
        mock_process = MagicMock(spec=asyncio.subprocess.Process)
        mock_process.pid = 12345
        assert ProcessTreeGuard.for_subprocess(mock_process) is None

    def test_close_is_idempotent(self) -> None:
        guard = ProcessTreeGuard(0)
        guard.close()
        guard.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Job Objects are Windows-only")
class TestWindowsProcessTreeGuard:
    _WORKER = textwrap.dedent(
        """
        import msvcrt
        import sys
        import time

        with open(sys.argv[1], "a+b") as lock:
            lock.write(b"x")
            lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            print("ready", flush=True)
            time.sleep(120)
        """
    )

    _LEADER = textwrap.dedent(
        """
        import subprocess
        import sys
        import time

        print("started", flush=True)
        assert sys.stdin.readline().strip() == "go"
        child = subprocess.Popen(
            [sys.executable, "-c", sys.argv[1], sys.argv[2]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert child.stdout is not None
        assert child.stdout.readline().strip() == "ready"
        print(child.pid, flush=True)
        if sys.argv[3] == "False":
            time.sleep(120)
        """
    )

    def test_returns_none_for_nonexistent_pid(self) -> None:
        assert ProcessTreeGuard.for_process(0xFFFFFFF) is None

    @pytest.mark.parametrize("leader_exited", [False, True])
    def test_close_reaps_descendant_and_releases_lock_immediately(
        self, tmp_path, leader_exited: bool
    ) -> None:
        if sys.platform != "win32":
            pytest.skip("Job Objects are Windows-only")
        import msvcrt

        lock_path = tmp_path / "writer.lock"
        parent = subprocess.Popen(
            [
                sys.executable,
                "-c",
                self._LEADER,
                self._WORKER,
                str(lock_path),
                str(leader_exited),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        child_pid: int | None = None
        guard: ProcessTreeGuard | None = None
        try:
            assert parent.stdout is not None
            assert parent.stdin is not None
            assert parent.stdout.readline().strip() == "started"

            guard = ProcessTreeGuard.for_process(parent.pid)
            assert guard is not None

            parent.stdin.write("go\n")
            parent.stdin.flush()
            child_pid = int(parent.stdout.readline().strip())

            if leader_exited:
                assert parent.wait(timeout=10) == 0
            else:
                parent.terminate()
                parent.wait(timeout=10)

            with lock_path.open("r+b") as lock:
                with pytest.raises(OSError):
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)

            guard.close()

            # Kernel file lock must already be released with zero polling/sleep.
            with lock_path.open("r+b") as lock:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            if guard is not None:
                guard.close()
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=5)
            if child_pid is not None:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(child_pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
