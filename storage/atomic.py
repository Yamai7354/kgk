"""Shared mutation boundaries for the built-in kernel composition.

Persistent SQLite uses one connection/transaction for history and projections.
Process-local indexes are restored on rollback as well. Custom storage backends
must provide their own transaction composition; no cross-database commit is implied.
"""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from functools import wraps
from threading import RLock


def atomic_mutation(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        boundary = getattr(self, "_atomic", nullcontext)
        with boundary():
            return method(self, *args, **kwargs)

    return wrapped


class AtomicMutation:
    def __init__(self, connection=None, participants=()):
        self.connection = connection
        self.participants = list(participants)
        self._lock = RLock()
        self._depth = 0
        self._notifications = []
        self.last_notification_error = None

    def after_commit(self, callback):
        """Queue passive notifications; rollback discards them."""
        with self._lock:
            if self._depth:
                self._notifications.append(callback)
            else:
                callback()

    @contextmanager
    def __call__(self):
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return

            snapshots = [
                (owner, name, deepcopy(getattr(owner, name))) for owner, names in self.participants for name in names
            ]
            self._depth = 1
            self._notifications = []
            try:
                if self.connection is not None:
                    self.connection.execute("BEGIN IMMEDIATE")
                yield
                if self.connection is not None:
                    self.connection.commit()
            except BaseException:
                self._notifications = []
                if self.connection is not None:
                    self.connection.rollback()
                for owner, name, value in snapshots:
                    setattr(owner, name, value)
                raise
            finally:
                self._depth = 0
            notifications, self._notifications = self._notifications, []
            self.last_notification_error = None
            for notify in notifications:
                try:
                    notify()
                except Exception as exc:
                    # A passive consumer cannot turn a successful commit into
                    # an apparent mutation failure. It owns its health signal.
                    self.last_notification_error = exc


@contextmanager
def sqlite_write(connection):
    """Join an enclosing mutation without committing its transaction early."""
    if connection.in_transaction:
        yield
    else:
        with connection:
            yield
