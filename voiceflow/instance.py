"""Per-data-folder singleton and local control signals, with no listening socket."""
from pathlib import Path
import os

if os.name == "nt":
    import msvcrt

    def _lock(handle):
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle):
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle):
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class Instance:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.file = None

    def acquire(self) -> bool:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.file = (self.directory / "instance.lock").open("a+b")
        self.file.seek(0, 2)
        if not self.file.tell():
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            _lock(self.file)
        except OSError:
            self.file.close()
            self.file = None
            return False
        # Stale signals must not be replayed after a restart.
        for command in ("settings", "quit"):
            (self.directory / f"{command}.signal").unlink(missing_ok=True)
        return True

    def signal(self, command: str):
        if command not in ("settings", "quit"):
            raise ValueError("Unknown instance command")
        (self.directory / f"{command}.signal").touch()

    def consume(self) -> str | None:
        for command in ("quit", "settings"):
            path = self.directory / f"{command}.signal"
            try:
                path.unlink()
                return command
            except FileNotFoundError:
                pass
        return None

    def close(self):
        if self.file:
            self.file.seek(0)
            _unlock(self.file)
            self.file.close()
            self.file = None
