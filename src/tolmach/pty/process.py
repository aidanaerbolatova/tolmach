"""A child process attached to a pseudo-terminal.

The kernel gives us a pair of connected file descriptors. The child (zsh) gets
the "slave" end as its stdin/stdout/stderr and believes it is a real terminal.
We keep the "master" end: bytes we write appear as keystrokes to the child,
bytes we read are whatever the child printed.
"""

import asyncio
import contextlib
import fcntl
import os
import pty
import signal
import struct
import termios
from collections.abc import Callable


class PtyProcess:
    def __init__(
        self,
        *,
        executable: str,
        argv: list[str],
        env: dict[str, str],
        cwd: str,
        cols: int,
        rows: int,
        on_output: Callable[[bytes], None],
        on_exit: Callable[[int], None],
    ) -> None:
        self._on_output = on_output
        self._on_exit = on_exit
        self._loop = asyncio.get_running_loop()
        self._write_buffer = b""
        self._reading = False
        self.exited = False

        # fork() clones this process. In the child (pid == 0) the slave end is
        # already wired to fds 0/1/2 and the child leads a new session, so
        # Ctrl+C in the terminal signals it and not us.
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            # Only exec from here: this is a copy of a threaded process.
            try:
                os.chdir(cwd)
                os.execve(executable, argv, env)
            finally:
                os._exit(127)

        os.set_blocking(self.fd, False)
        self.resize(cols, rows)
        self.resume()

    # --- reading -----------------------------------------------------------

    def resume(self) -> None:
        if not self._reading and not self.exited:
            self._loop.add_reader(self.fd, self._readable)
            self._reading = True

    def pause(self) -> None:
        """Stop reading. The kernel buffer fills up and the child blocks on write."""
        if self._reading:
            self._loop.remove_reader(self.fd)
            self._reading = False

    def _readable(self) -> None:
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:  # EIO: the child closed its end
            data = b""
        if data:
            self._on_output(data)
        else:
            self._finish()

    def _finish(self) -> None:
        if self.exited:
            return
        self.exited = True
        self.pause()
        self._loop.remove_writer(self.fd)
        with contextlib.suppress(OSError):
            os.close(self.fd)
        self._loop.create_task(self._reap())

    async def _reap(self) -> None:
        # waitpid collects the exit status; without it the child stays a zombie.
        try:
            _, status = await asyncio.to_thread(os.waitpid, self.pid, 0)
            code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            code = -1
        self._on_exit(code)

    # --- writing -----------------------------------------------------------

    def write(self, data: bytes) -> None:
        if self.exited or not data:
            return
        self._write_buffer += data
        self._flush()

    def _flush(self) -> None:
        try:
            written = os.write(self.fd, self._write_buffer)
            self._write_buffer = self._write_buffer[written:]
        except BlockingIOError:
            pass
        except OSError:
            self._write_buffer = b""
        if self._write_buffer:
            self._loop.add_writer(self.fd, self._flush)
        else:
            self._loop.remove_writer(self.fd)

    # --- control -----------------------------------------------------------

    def resize(self, cols: int, rows: int) -> None:
        """Tell the kernel the window size; it sends SIGWINCH to the child."""
        if self.exited:
            return
        size = struct.pack("HHHH", max(rows, 1), max(cols, 1), 0, 0)
        with contextlib.suppress(OSError):
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, size)

    def hidden_input(self) -> bool:
        """True while a program reads a password.

        sudo and ssh read passwords line by line (ICANON on) with echo off.
        A shell prompt also has echo off, but it reads key by key (ICANON off)
        and draws the characters itself, so it does not match.
        """
        if self.exited:
            return False
        try:
            flags = termios.tcgetattr(self.fd)[3]
        except termios.error:
            return False
        return not flags & termios.ECHO and bool(flags & termios.ICANON)

    def terminate(self) -> None:
        """Hang up, as a closed terminal window would; kill if that is ignored."""
        if self.exited:
            return
        self._signal(signal.SIGHUP)
        self._loop.call_later(2.0, self._signal, signal.SIGKILL)

    def _signal(self, sig: int) -> None:
        if not self.exited:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, sig)
