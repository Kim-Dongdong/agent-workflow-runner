"""The one lock of a registered working copy. Every entry that changes its records takes it."""
import contextlib
import os


@contextlib.contextmanager
def exclusive(root):
    """A nonblocking OS lock prevents two local MCP sessions racing the same batch.

    The conversation path and the terminal path take this same lock, once, at their entry. Nothing below
    an entry takes it again: a second handle of the same process would refuse itself."""
    root.mkdir(exist_ok=True, parents=True)
    with (root / "control.lock").open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            lock = lambda: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(f, fcntl.LOCK_NB | fcntl.LOCK_EX)
            unlock = lambda: fcntl.flock(f, fcntl.LOCK_UN)
        try:
            lock()
        except OSError:
            raise ValueError("같은 저장소에서 다른 매니저가 처리 중입니다. 상태를 먼저 확인하세요.") from None
        try:
            yield
        finally:
            unlock()
