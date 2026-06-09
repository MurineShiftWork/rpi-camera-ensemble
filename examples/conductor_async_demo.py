#!/usr/bin/env python3

import asyncio
import threading
import time
from datetime import datetime

import aiohttp
import uvicorn
from fastapi import FastAPI

# ==============================================================================
# FastAPI Test Server
# ==============================================================================

app = FastAPI()


@app.get("/ping")
def ping_endpoint():
    timestamp = datetime.now().isoformat()
    print(f"[API] Received ping at {timestamp}")
    return {"message": "pong", "timestamp": timestamp}


# ==============================================================================
# Minimal Conductor with Background Async Loop
# ==============================================================================


class Conductor:
    def __init__(self, api_url: str = "http://localhost:8000"):
        self.api_url = api_url
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session: aiohttp.ClientSession | None = None

    def __enter__(self):
        print("[Conductor] Starting background async loop...")

        # Start background thread with event loop
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_background_loop, daemon=True)
        self._thread.start()

        # Wait a moment for loop to be ready
        time.sleep(0.1)

        # Initialize HTTP session in background thread
        future = asyncio.run_coroutine_threadsafe(self._setup_session(), self._loop)
        future.result(timeout=5)

        print("[Conductor] Background services started")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        print("[Conductor] Shutting down...")

        # Close session and stop loop
        future = asyncio.run_coroutine_threadsafe(self._cleanup(), self._loop)
        future.result(timeout=5)

        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)
        print("[Conductor] Shutdown complete")

    def _run_background_loop(self):
        """Background thread that runs the async event loop"""
        asyncio.set_event_loop(self._loop)
        print("[Background] Event loop started")
        self._loop.run_forever()
        print("[Background] Event loop stopped")

    async def _setup_session(self):
        """Initialize HTTP session in background thread"""
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.0))
        print("[Background] HTTP session created")

    async def _cleanup(self):
        """Cleanup resources in background thread"""
        if self._session:
            await self._session.close()
            print("[Background] HTTP session closed")

    def ping(self) -> dict:
        """
        Synchronous method that makes async HTTP request via background loop.
        User doesn't see any async keywords!
        """
        print(f"[Conductor] Sending ping to {self.api_url}/ping...")
        start_time = time.time()

        # Submit async work to background thread and wait for result
        future = asyncio.run_coroutine_threadsafe(self._async_ping(), self._loop)
        result = future.result(timeout=10)

        elapsed = (time.time() - start_time) * 1000
        print(f"[Conductor] Ping completed in {elapsed:.1f}ms")

        return result

    async def _async_ping(self) -> dict:
        """Actual async implementation - hidden from user"""
        async with self._session.get(f"{self.api_url}/ping") as response:
            data = await response.json()
            print(f"[Background] Got response: {data}")
            return data


# ==============================================================================
# Demo Usage
# ==============================================================================


def start_api_server():
    """Start FastAPI server in background thread"""
    uvicorn.run(app, host="localhost", port=8000, log_level="warning")


def main():
    print("=== Conductor Background Async Demo ===\n")

    # Start API server in background thread
    api_thread = threading.Thread(target=start_api_server, daemon=True)
    api_thread.start()
    print("[Main] FastAPI server starting...")
    time.sleep(1)  # Let server start

    # Use Conductor with clean synchronous interface
    print("\n[Main] Creating Conductor context...")

    with Conductor() as conductor:
        print(f"[Main] Current time: {datetime.now().isoformat()}")
        print()

        # Make some ping requests - no async keywords needed!
        for i in range(3):
            print(f"--- Ping {i + 1} ---")
            result = conductor.ping()
            print(f"[Main] Result: {result['message']} at {result['timestamp']}")
            print()
            time.sleep(0.5)

        print("[Main] Doing other work...")
        time.sleep(1)

        print("--- Final Ping ---")
        result = conductor.ping()
        print(f"[Main] Final result: {result['message']} at {result['timestamp']}")

    print("\n[Main] Demo complete!")


if __name__ == "__main__":
    main()
