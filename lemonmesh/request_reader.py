"""Absolute request-read deadlines; each raw read uses only remaining time."""
import time


class DeadlineReader:
    def __init__(self, stream, connection, expired):
        self.stream, self.connection, self.expired = stream, connection, expired
        self.buffer = bytearray()
        self.deadline = self.phase = None
        self.reported = False

    def set_phase(self, name, seconds=None):
        self.phase = name
        self.deadline = time.monotonic() + seconds if seconds is not None else None
        self.reported = False
        if self.deadline is None:
            self.connection.settimeout(30)

    def _timeout(self):
        if not self.reported:
            self.reported = True
            self.expired(self.phase)
        raise TimeoutError("Client upload deadline exceeded")

    def _check(self):
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                self._timeout()
            self.connection.settimeout(remaining)

    def _fill(self):
        self._check()
        try:
            chunk = self.stream.read1(8192)
        except TimeoutError:
            self._timeout()
        self.buffer.extend(chunk)
        return bool(chunk)

    def readline(self, limit=-1):
        while True:
            self._check()
            newline = self.buffer.find(b"\n")
            end = newline + 1 if newline >= 0 else len(self.buffer)
            if limit >= 0:
                end = min(end, limit)
            if newline >= 0 or (limit >= 0 and len(self.buffer) >= limit):
                result = bytes(self.buffer[:end])
                del self.buffer[:end]
                return result
            if not self._fill():
                result = bytes(self.buffer)
                self.buffer.clear()
                return result

    def read(self, size):
        result = bytearray()
        while len(result) < size:
            self._check()
            if not self.buffer and not self._fill():
                break
            count = min(size - len(result), len(self.buffer))
            result.extend(self.buffer[:count])
            del self.buffer[:count]
        return bytes(result)

    def close(self):
        self.stream.close()
