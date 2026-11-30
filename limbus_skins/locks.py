"""One limbus-skins at a time on a data folder: a build and a launch (or two builds) used to write
the same files at once. The lock is the system's own on <data>/lock, so a crash or a kill frees it."""
import os
import sys
import time

WINDOWS = sys.platform == "win32"


def _say(line):
    print(line, file=sys.stderr, flush=True)        # seen even where the output is piped away


class Lock:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "lock")
        self._f = None

    def _take(self):
        if WINDOWS:
            import msvcrt
            self._f.seek(0)
            msvcrt.locking(self._f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def acquire(self, log=_say, timeout=3600, every=0.5):
        """Wait for the other limbus-skins, saying so once. True once it is ours; False after
        timeout seconds, or where the folder can't be locked at all (then: as without a lock)."""
        if self._f:
            return True
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._f = open(self.path, "a+b")
        except OSError as e:
            log(f"warning: {self.path} can't be opened ({e}) - carrying on without a lock")
            return False
        start, told = time.monotonic(), False
        while True:
            try:
                self._take()
                return True
            except OSError:
                if time.monotonic() - start >= timeout:
                    self.release()
                    return False
                if not told:
                    log("another limbus-skins is at work - waiting for it to finish...")
                    told = True
                time.sleep(every)

    def release(self):
        f, self._f = self._f, None
        if f:
            f.close()                       # closing it frees the lock
