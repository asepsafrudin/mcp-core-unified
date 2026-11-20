"""
ProcessGuard: Eksekusi subprocess aman dengan batas waktu (timeout) terikat
dan pembersihan proses anak / grup proses (os.killpg) saat timeout.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from typing import List, Optional, Union


@dataclass
class ProcessResult:
    command: Union[str, List[str]]
    returncode: int
    stdout: str
    stderr: str
    success: bool
    timed_out: bool = False
    elapsed_seconds: float = 0.0


class ProcessGuard:
    @staticmethod
    def run_sync(
        cmd: Union[str, List[str]],
        timeout: float = 30.0,
        cwd: Optional[str] = None,
        env: Optional[dict] = None,
        shell: bool = False,
    ) -> ProcessResult:
        start_time = time.monotonic()
        timed_out = False
        stdout_str = ""
        stderr_str = ""
        retcode = -1

        try:
            # start_new_session=True agar process group terisolasi (bisa di-killpg)
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=cwd,
                env=env,
                shell=shell,
                start_new_session=True,
            )
            try:
                stdout_str, stderr_str = proc.communicate(timeout=timeout)
                retcode = proc.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    stdout_str, stderr_str = proc.communicate(timeout=2.0)
                except Exception:
                    pass
                retcode = -9
        except Exception as e:
            stderr_str = str(e)
            retcode = -1

        elapsed = time.monotonic() - start_time
        return ProcessResult(
            command=cmd,
            returncode=retcode,
            stdout=stdout_str or "",
            stderr=stderr_str or "",
            success=(retcode == 0 and not timed_out),
            timed_out=timed_out,
            elapsed_seconds=elapsed,
        )


def run_guarded_command(
    cmd: Union[str, List[str]],
    timeout: float = 30.0,
    cwd: Optional[str] = None,
    env: Optional[dict] = None,
    shell: bool = False,
) -> ProcessResult:
    return ProcessGuard.run_sync(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell)
