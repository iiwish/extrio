"""Single-loop job reservations and the shared Chromium launch budget."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar


class Slot:
    """A resizable semaphore. Reductions drain existing holders without cancellation."""

    def __init__(self, limit):
        self.used = 0
        self.limit = limit
        self.changed = asyncio.Event()

    def resize(self, limit):
        self.limit = limit
        self.changed.set()

    async def acquire(self):
        while self.used >= self.limit:
            self.changed.clear()
            await self.changed.wait()
        self.used += 1

    def release(self):
        self.used -= 1
        self.changed.set()


_browser: ContextVar[Slot | None] = ContextVar("browser_slot", default=None)


@asynccontextmanager
async def browser_stage():
    slot = _browser.get()
    if slot:
        await slot.acquire()
    try:
        yield
    finally:
        if slot:
            slot.release()


def lane_for(job):
    return job["payload"].get("slot", "http") if job["kind"] == "run" else "ai"


class WorkerSlots:
    def __init__(self, settings):
        self.lanes = {key: Slot(0) for key in ("http", "browser", "ai")}
        self.resize(settings)

    def resize(self, settings):
        self.settings = settings
        for key, slot in self.lanes.items():
            slot.resize(getattr(settings, key + "Slots"))

    def available(self):
        return tuple(k for k, slot in self.lanes.items() if slot.used < slot.limit)

    def snapshot(self):
        return {k: {"used": slot.used, "limit": slot.limit} for k, slot in self.lanes.items()}

    @asynccontextmanager
    async def reserved(self, job):
        lane = lane_for(job)
        # Browser jobs already hold a permit. Exploration and legacy HTTP jobs
        # acquire the same semaphore only while they actually own a browser.
        token = _browser.set(None if lane == "browser" else self.lanes["browser"])
        try:
            yield
        finally:
            _browser.reset(token)
            self.lanes[lane].release()

    def try_claim(self, job):
        slot = self.lanes[lane_for(job)]
        if slot.used >= slot.limit:
            return False
        slot.used += 1
        return True
