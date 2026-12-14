import json
import asyncio
from typing import List
from fastapi import WebSocket

class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        print(f"🔌 Client connected. Total active connections: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            print(f"🔌 Client disconnected. Total active connections: {len(self.active_connections)}")

    async def broadcast(self, message: dict):
        """Broadcasts a JSON message to all active WebSocket clients."""
        for connection in list(self.active_connections):
            try:
                await connection.send_text(json.dumps(message))
            except Exception:
                self.disconnect(connection)

# Global manager instance
manager = ConnectionManager()

def broadcast_signal_from_thread(loop, message: dict):
    """Helper to safely queue broadcasting from a synchronous background thread into FastAPI's async event loop."""
    if loop is not None:
        asyncio.run_coroutine_threadsafe(manager.broadcast(message), loop)
    else:
        print("⚠️ Cannot broadcast: No active asyncio event loop found.")
