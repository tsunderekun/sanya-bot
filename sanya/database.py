import asyncio
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .repository import Repository
from .schema import initialize


class Database:
    """One connection, owned by one thread; each repository call runs in full there."""

    def __init__(self, path: str | Path):
        self.path = path
        self._worker = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="sanya-sqlite"
        )
        self._repo: Repository | None = None
        self._opened = False
        self._closed = False

    def _open(self):
        in_memory = str(self.path) == ":memory:"
        for attempt in range(3):
            conn = sqlite3.connect(self.path, timeout=10)
            try:
                conn.row_factory = sqlite3.Row
                if not in_memory:
                    journal = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                    if journal.lower() != "wal":
                        raise RuntimeError(
                            f"SQLite journal mode is {journal}, expected WAL"
                        )
                conn.execute("BEGIN IMMEDIATE")
                with conn:
                    initialize(conn)
            except sqlite3.OperationalError as exc:
                conn.close()
                if "locked" in str(exc).lower() and attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise
            except BaseException:
                conn.close()
                raise
            self._repo = Repository(conn)
            self._opened = True
            return

    async def __aenter__(self):
        if self._opened or self._closed:
            raise RuntimeError("Database cannot be entered more than once")
        try:
            await self._submit(self._open)
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *_):
        if self._closed:
            return

        def close():
            if self._repo is not None:
                self._repo.connection.close()
                self._repo = None

        try:
            if self._opened:
                await self._submit(close)
        finally:
            self._closed = True
            await asyncio.to_thread(self._worker.shutdown)

    async def _submit(self, operation):
        return await asyncio.get_running_loop().run_in_executor(self._worker, operation)

    async def run(self, method, /, *args, **kwargs):
        if self._closed:
            raise RuntimeError("Database is closed")
        if not self._opened or self._repo is None:
            raise RuntimeError("Database is not opened; use 'async with Database(...)'")

        def call():
            for attempt in range(3):
                try:
                    return method(self._repo, *args, **kwargs)
                except sqlite3.OperationalError as exc:
                    if (
                        "locked" in str(exc).lower()
                        and attempt < 2
                    ):
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    raise

        return await self._submit(call)
