import asyncio
from typing import Dict, Set
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from loguru import logger

router = APIRouter(prefix="/ws", tags=["websocket"])


class ConnectionManager:
    def __init__(self):
        # device_id -> set of WebSockets
        self.active_connections: Dict[str, Set[WebSocket]] = {}

    async def connect(self, device_id: str, websocket: WebSocket):
        await websocket.accept()
        if device_id not in self.active_connections:
            self.active_connections[device_id] = set()
        self.active_connections[device_id].add(websocket)
        logger.info(f"WebSocket client connected to live stream of '{device_id}'")

    def disconnect(self, device_id: str, websocket: WebSocket):
        if device_id in self.active_connections:
            self.active_connections[device_id].discard(websocket)
            if not self.active_connections[device_id]:
                del self.active_connections[device_id]
        logger.info(f"WebSocket client disconnected from '{device_id}'")

    async def broadcast_to_device(self, device_id: str, message: dict):
        if device_id in self.active_connections:
            dead_sockets = set()
            for connection in self.active_connections[device_id]:
                try:
                    await connection.send_json(message)
                except Exception:
                    dead_sockets.add(connection)
            for dead in dead_sockets:
                self.active_connections[device_id].discard(dead)


ws_manager = ConnectionManager()


@router.websocket("/live/{device_id}")
async def websocket_live_stream(websocket: WebSocket, device_id: str):
    """
    Real-time WebSocket feed for live FFT, spectrum, and 1 Hz metrics streaming to web dashboards.
    """
    await ws_manager.connect(device_id, websocket)
    try:
        while True:
            # Keep connection alive / listen for client heartbeat
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        ws_manager.disconnect(device_id, websocket)
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
        ws_manager.disconnect(device_id, websocket)
