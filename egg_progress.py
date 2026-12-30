"""Time-based progress and path-specific error context for egg publication."""
from contextlib import contextmanager
from datetime import timedelta
from math import ceil
from subprocess import CalledProcessError
from threading import Event, Lock, Thread
from time import monotonic

INTERVAL = 10


@contextmanager
def operation(action, path):
    """Keep the actual exception type, including missing-file and timeout errors."""
    try:
        yield
    except Exception as exc:
        exc.add_note(f'{action} [{path}]')
        raise


def failure(exc):
    # Avoid displaying command lines or login arguments for failed subprocesses.
    detail = (f'process exited with status {exc.returncode}' if isinstance(exc, CalledProcessError)
              else str(exc) or 'no further detail')
    steps = getattr(exc, '__notes__', ())
    message = ' -> '.join([*reversed(steps), f'{type(exc).__name__}: {detail}'])
    prior = exc.__cause__ or exc.__context__
    if prior and getattr(prior, '__notes__', ()):
        # In particular, retain the failing file if the connection also dies at unlock.
        message += f'\nEarlier failure: {failure(prior)}'
    return message


class Progress:
    """Report on a timer even when every SFTP worker is blocked on a read."""

    def __init__(self, label, total, unit='files'):
        self.label, self.total, self.unit = label, total, unit
        self.done = 0
        self.lock = Lock()
        self.stop = Event()
        self.thread = Thread(target=self._watch, daemon=True)

    def advance(self):
        with self.lock:
            self.done += 1

    def report(self):
        with self.lock:
            done = self.done
        elapsed = max(0, monotonic() - self.start)
        rate = done / elapsed if elapsed else 0
        remaining = max(0, self.total - done)
        eta = str(timedelta(seconds=ceil(remaining / rate))) if rate else 'estimating'
        percent = min(99.99, 100 * done / self.total) if remaining else 100
        print(f'{self.label} | {done:,}/{self.total:,} {self.unit} ({percent:.2f}%)'
              f' | elapsed {timedelta(seconds=int(elapsed))} | {rate:.2f} {self.unit}/s | ETA {eta}',
              flush=True)

    def _watch(self):
        while not self.stop.wait(INTERVAL):
            self.report()

    def __enter__(self):
        self.start = monotonic()
        if self.total:
            self.report()
            self.thread.start()
        return self

    def __exit__(self, *exc):
        if self.total:
            self.stop.set()
            self.thread.join()
            self.report()
