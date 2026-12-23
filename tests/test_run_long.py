"""The long-call helper: progress, queueing and cancellation around a worker thread."""
from __future__ import annotations

import threading

import anyio
import pytest
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from principle_graph.serve import run_long


class _Context:
    def __init__(self):
        self.reports: list[tuple[float, str]] = []

    async def report_progress(self, progress, total=None, message=None):
        self.reports.append((progress, message))


async def _until(predicate):
    with anyio.fail_after(5):
        while not predicate():
            await anyio.sleep(0.005)


def test_progress_increases_while_waiting_and_while_running():
    async def run():
        ctx, lock, gate = _Context(), anyio.Lock(), threading.Event()
        results = []

        def work(on_progress):
            on_progress("extract", 1, 3)
            gate.wait(5)
            return "done"

        async def call():
            results.append(await run_long(ctx, work, lock=lock, heartbeat=0.01))

        async with anyio.create_task_group() as tasks:
            async with lock:
                tasks.start_soon(call)
                await _until(lambda: len(ctx.reports) >= 3)
                assert {message for _, message in ctx.reports} == {"waiting"}
            await _until(lambda: [m for _, m in ctx.reports].count("extract 1/3") >= 3)
            gate.set()

        assert results == ["done"]
        assert not lock.locked()
        values = [value for value, _ in ctx.reports]
        assert values == sorted(set(values))

    anyio.run(run)


def test_cancel_stops_the_worker_at_its_next_check_then_frees_the_lock():
    async def run():
        ctx, lock = _Context(), anyio.Lock()
        started, gate = threading.Event(), threading.Event()
        steps = []

        def work(on_progress):
            started.set()
            gate.wait(5)
            on_progress("commit", 1, 1)
            steps.append("committed")

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(lambda: run_long(ctx, work, lock=lock))
            await _until(started.is_set)
            tasks.cancel_scope.cancel()
            with anyio.CancelScope(shield=True):
                await anyio.sleep(0.05)
                assert lock.locked()
                gate.set()

        assert steps == []
        assert not lock.locked()

    anyio.run(run)


def test_work_errors_reach_the_caller_and_free_the_lock():
    async def run():
        lock = anyio.Lock()

        def work(_on_progress):
            raise KeyError("boom")

        with pytest.raises(KeyError):
            await run_long(_Context(), work, lock=lock)
        assert not lock.locked()

    anyio.run(run)


def test_a_client_sees_progress_and_its_cancel_reaches_the_worker():
    server = MCPServer("t")
    lock = anyio.Lock()
    stopped = threading.Event()

    def work(on_progress):
        try:
            while True:
                on_progress("extract", 1, 2)
                threading.Event().wait(0.01)
        except BaseException:
            stopped.set()
            raise

    @server.tool()
    async def slow(ctx: Context) -> str:
        return await run_long(ctx, work, lock=lock)

    async def run():
        messages = []

        async def on_progress(_progress, _total, message):
            messages.append(message)

        async with Client(server) as client:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(lambda: client.call_tool(
                    "slow", {}, progress_callback=on_progress))
                await _until(lambda: "extract 1/2" in messages)
                tasks.cancel_scope.cancel()
            await _until(lambda: stopped.is_set() and not lock.locked())

    anyio.run(run)
