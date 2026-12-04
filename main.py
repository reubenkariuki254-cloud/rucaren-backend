from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional, Dict, List
import asyncio
import time
import uuid

app = FastAPI(title="Rucaren SmartHub MT5 EA Bridge")

# Allow your mobile frontend and MT5 terminal to communicate with Render
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Simple secret key so only your MT5 terminal can pull commands
BRIDGE_SECRET = "RUCAREN_SECRET_2026"

# In-memory state storing live MT5 account balances & command queues
account_balances: Dict[str, dict] = {
    "syntx": {"balance": 0.0, "equity": 0.0, "last_seen": 0},
    "pro": {"balance": 0.0, "equity": 0.0, "last_seen": 0}
}

# Live symbol lists reported by each MT5 account ("syntx" vs "pro")
account_symbols: Dict[str, List[str]] = {
    "syntx": [],
    "pro": []
}

command_queues: Dict[str, List[dict]] = {
    "syntx": [],
    "pro": []
}

executed_tickets: Dict[str, str] = {}

class OrderRequest(BaseModel):
    symbol: str
    direction: str
    lot: float
    sl: Optional[float] = 0.0
    tp1: Optional[float] = 0.0
    tp2: Optional[float] = 0.0
    tp3: Optional[float] = 0.0
    accountType: str = "syntx"

class CloseRequest(BaseModel):
    position_id: str
    accountType: str = "syntx"

class EAHeartbeat(BaseModel):
    accountType: str = "syntx"
    balance: float
    equity: float
    secret: str
    symbols: Optional[List[str]] = None

class EAConfirmation(BaseModel):
    command_id: str
    mt5_ticket: str
    success: bool
    error: Optional[str] = None

# =====================================================================
# ENDPOINTS FOR YOUR MOBILE FRONTEND (index.html)
# =====================================================================

@app.get("/health")
async def health_check():
    return {
        "status": "online",
        "mode": "MT5 EA Bridge",
        "syntx_connected": (time.time() - account_balances["syntx"]["last_seen"]) < 15,
        "pro_connected": (time.time() - account_balances["pro"]["last_seen"]) < 15
    }

@app.get("/balance")
async def get_balance(type: str = "syntx"):
    acc = type.lower()
    if acc not in account_balances:
        acc = "syntx"
    return {
        "success": True,
        "balance": account_balances[acc]["balance"],
        "equity": account_balances[acc]["equity"]
    }

@app.get("/symbols")
async def get_symbols(type: str = "syntx"):
    acc = type.lower()
    if acc not in account_symbols:
        acc = "syntx"
    return {
        "success": True,
        "accountType": acc,
        "symbols": account_symbols[acc]
    }

@app.post("/order")
async def place_order(order: OrderRequest):
    acc = order.accountType.lower()
    if acc not in command_queues:
        acc = "syntx"

    # Check if MT5 EA is actively polling Render (within last 15 seconds)
    if (time.time() - account_balances[acc]["last_seen"]) > 15:
        return {"success": False, "detail": f"MT5 EA ({acc.upper()}) is offline. Check VPS."}

    cmd_id = str(uuid.uuid4())[:8]
    command = {
        "command_id": cmd_id,
        "action": "OPEN",
        "symbol": order.symbol,
        "direction": order.direction.upper(),
        "lot": round(float(order.lot), 2),
        "sl": round(float(order.sl or 0.0), 5),
        "tp": round(float(order.tp1 or 0.0), 5)
    }
    command_queues[acc].append(command)

    # Wait up to 4 seconds for MT5 EA to execute and return the real MT5 ticket
    start_wait = time.time()
    while time.time() - start_wait < 4.0:
        if cmd_id in executed_tickets:
            ticket = executed_tickets.pop(cmd_id)
            if ticket.startswith("ERR:"):
                return {"success": False, "detail": ticket}
            return {"success": True, "position_id": ticket}
        await asyncio.sleep(0.2)

    return {"success": True, "position_id": f"QUEUED-{cmd_id}"}

@app.post("/close")
async def close_position(req: CloseRequest):
    # Queue close command for both syntx and pro in case accountType wasn't sent
    for acc in ["syntx", "pro"]:
        command_queues[acc].append({
            "command_id": str(uuid.uuid4())[:8],
            "action": "CLOSE",
            "ticket": str(req.position_id)
        })
    return {"success": True, "message": f"Close sent for {req.position_id}"}

# =====================================================================
# ENDPOINTS FOR YOUR MT5 EXPERT ADVISOR (RucarenBridge.mq5)
# =====================================================================

@app.post("/ea/sync")
async def ea_sync(hb: EAHeartbeat):
    if hb.secret != BRIDGE_SECRET:
        raise HTTPException(status_code=401, detail="Invalid EA Secret")

    acc = hb.accountType.lower()
    if acc not in account_balances:
        acc = "syntx"

    account_balances[acc]["balance"] = hb.balance
    account_balances[acc]["equity"] = hb.equity
    account_balances[acc]["last_seen"] = time.time()

    # Save the latest symbol list from this MT5 terminal if provided
    if hb.symbols is not None:
        cleaned = [s.strip() for s in hb.symbols if s and s.strip()]
        if cleaned:
            account_symbols[acc] = cleaned

    # Pop the oldest pending command for this MT5 terminal
    next_cmd = command_queues[acc].pop(0) if command_queues[acc] else {"action": "NONE"}
    return next_cmd

@app.post("/ea/confirm")
async def ea_confirm(conf: EAConfirmation):
    if conf.success:
        executed_tickets[conf.command_id] = conf.mt5_ticket
    else:
        executed_tickets[conf.command_id] = f"ERR:{conf.error}"
    return {"status": "recorded"}
