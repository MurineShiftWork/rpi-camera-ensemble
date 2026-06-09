import asyncio
import threading
import time
from datetime import datetime

import aiohttp
import uvicorn
from fastapi import FastAPI

# ==============================================================================
# FastAPI Test Server (simulating multiple camera agents)
# ==============================================================================

app = FastAPI()


@app.get("/agent/{agent_id}/ping")
def ping_agent(agent_id: str):
    timestamp = datetime.now().isoformat()
    print(f"[API-{agent_id}] Received ping at {timestamp}")

    # Simulate different response times for different agents
    if agent_id == "cam2":
        time.sleep(0.1)  # Slower agent
    elif agent_id == "cam3":
        time.sleep(0.05)  # Medium agent

    return {"agent": agent_id, "message": "pong", "timestamp": timestamp}


# ==============================================================================
# Conductor with Concurrent Operations
# ==============================================================================


class Conductor:
    def __init__(self, agent_urls: dict[str, str]):
        self.agent_urls = (
            agent_urls  # {"cam1": "http://localhost:8000/agent/cam1", ...}
        )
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

    def ping_all(self) -> dict[str, dict]:
        """
        Ping all agents concurrently - key feature for camera ensemble!
        Returns when ALL agents respond (or timeout)
        """
        print(f"[Conductor] Pinging {len(self.agent_urls)} agents concurrently...")
        start_time = time.time()

        # Submit concurrent work to background thread
        future = asyncio.run_coroutine_threadsafe(self._async_ping_all(), self._loop)
        results = future.result(timeout=10)

        elapsed = (time.time() - start_time) * 1000
        print(f"[Conductor] All pings completed in {elapsed:.1f}ms")

        return results

    async def _async_ping_all(self) -> dict[str, dict]:
        """Concurrent async implementation - hidden from user"""
        tasks = []
        for agent_name, base_url in self.agent_urls.items():
            task = self._ping_single_agent(agent_name, f"{base_url}/ping")
            tasks.append(task)

        # Wait for ALL to complete concurrently
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Format results
        output = {}
        for i, (agent_name, _) in enumerate(self.agent_urls.items()):
            result = results[i]
            if isinstance(result, Exception):
                output[agent_name] = {"error": str(result)}
            else:
                output[agent_name] = result

        return output

    async def _ping_single_agent(self, agent_name: str, url: str) -> dict:
        """Ping single agent"""
        print(f"[Background] Pinging {agent_name}...")
        async with self._session.get(url) as response:
            data = await response.json()
            print(f"[Background] {agent_name} responded: {data['message']}")
            return data


# ==============================================================================
# Demo Usage
# ==============================================================================


def start_api_server():
    """Start FastAPI server in background thread"""
    uvicorn.run(app, host="localhost", port=8004, log_level="warning")


def main():
    print("=== Concurrent Camera Ping Demo ===\n")

    # Start API server in background thread
    api_thread = threading.Thread(target=start_api_server, daemon=True)
    api_thread.start()
    print("[Main] FastAPI server starting...")
    time.sleep(1)  # Let server start

    # Configure multiple "camera agents"
    agent_urls = {
        "cam1": "http://localhost:8004/agent/cam1",  # Fast agent
        "cam2": "http://localhost:8004/agent/cam2",  # Slow agent (100ms delay)
        "cam3": "http://localhost:8004/agent/cam3",  # Medium agent (50ms delay)
        "cam4": "http://localhost:8004/agent/cam4",  # Fast agent
    }

    print(f"\n[Main] Testing with {len(agent_urls)} camera agents")
    print(f"[Main] Current time: {datetime.now().isoformat()}")
    print()

    with Conductor(agent_urls) as conductor:
        # Test concurrent pings - this would take ~600ms sequentially
        # but completes in ~100ms (limited by slowest agent)
        print("--- Concurrent Ping Test ---")
        results = conductor.ping_all()

        print("\n[Main] Results:")
        for agent_name, result in results.items():
            if "error" in result:
                print(f"  {agent_name}: ERROR - {result['error']}")
            else:
                print(f"  {agent_name}: {result['message']} at {result['timestamp']}")

        # print("\n[Main] Notice: All 4 agents responded in ~100ms total")
        # print("      (vs ~200ms if done sequentially)")
        # print("HAHA! too funny to claim this without showing it :D")

        print("\n--- Second Concurrent Test ---")
        time.sleep(0.5)
        results = conductor.ping_all()

    print("\n[Main] Demo complete!")


if __name__ == "__main__":
    main()
