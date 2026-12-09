from fastapi import FastAPI, BackgroundTasks, WebSocket, WebSocketDisconnect, Query, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import asyncio
import threading
import json
import os
import glob
import re
import sys
import webbrowser
import time
from mmbot import MarketMaker, BotConfig
from tunnel_manager import tunnel_mgr

def get_resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)

app = FastAPI()

# 내장 무중단 우회 터널 워치독 시작 (DigiFinex 전용 127.0.0.1:10808, Biconomy는 직결 고정 IP)
try:
    tunnel_mgr.start_background_watchdog()
except Exception as e:
    print(f"[Tunnel] 초기 기동 예외: {e}")

# ── 멀티 봇 매니저 (거래소/심볼별 완전 분리 운용) ─────────────────
configs: dict[str, BotConfig] = {}
bots: dict[str, MarketMaker] = {}
bot_threads: dict[str, threading.Thread] = {}
active_bot_id: str = "digifinex"
start_time = time.time()
DISABLED_BOT_IDS = {"digifinex"} if os.environ.get("AIR_ONLY") == "1" else {"biconomy"}

def register_bot(bot_id: str, config_path: str, default_exchange: str = "digifinex", default_symbol: str = "CTB_USDT", start_thread: bool = False):
    cfg = BotConfig(config_path=config_path, bot_id=bot_id)
    if bot_id in DISABLED_BOT_IDS:
        cfg.is_running = False
        cfg.user_stopped = True
    if not os.path.exists(config_path):
        cfg.exchange = default_exchange
        cfg.symbol = default_symbol
        cfg.name = f"{default_exchange.upper()} ({default_symbol})"
        if default_exchange == "biconomy":
            cfg.target_price = 0.00004
            cfg.price_min = 0.000035
            cfg.price_max = 0.000045
            cfg.price_step = 0.0000005
            cfg.micro_gap = 0.00000005
            cfg.micro_width = 0.0000004
        cfg.save_config()
    mm = MarketMaker(cfg)
    configs[bot_id] = cfg
    bots[bot_id] = mm
    if start_thread and bot_id not in bot_threads and bot_id not in DISABLED_BOT_IDS:
        t = threading.Thread(target=mm.run_mm_loop, daemon=True)
        bot_threads[bot_id] = t
        t.start()
    return cfg, mm

def init_all_bots():
    air_only = os.environ.get("AIR_ONLY") == "1"
    # 1. 기본 DigiFinex 봇 로드 (기존 config.json 이 있으면 config_digifinex.json 생성/동기화)
    if not os.path.exists("config_digifinex.json") and os.path.exists("config.json"):
        try:
            with open("config.json", "r", encoding="utf-8") as f:
                data = json.load(f)
            data["bot_id"] = "digifinex"
            data["name"] = f"DIGIFINEX ({data.get('symbol', 'CTB_USDT')})"
            with open("config_digifinex.json", "w", encoding="utf-8") as f2:
                json.dump(data, f2, indent=4)
        except Exception:
            pass

    if air_only:
        register_bot("biconomy", "config_biconomy.json", default_exchange="biconomy", default_symbol="AIR_USDT")
    else:
        register_bot("digifinex", "config_digifinex.json", default_exchange="digifinex", default_symbol="CTB_USDT")

    # 추가 생성된 config_*.json 자동 검색 로드
    for path in sorted(glob.glob("config_*.json")):
        fname = os.path.basename(path)
        m = re.match(r"^config_([a-zA-Z0-9_\-]+)\.json$", fname)
        if m:
            bid = m.group(1).lower()
            if bid not in bots and not (air_only and bid == "digifinex"):
                register_bot(bid, path)

if os.environ.get("AIR_ONLY") == "1":
    active_bot_id = "biconomy"
init_all_bots()

def resolve_bot(bot_id: str = None, data: dict = None) -> tuple[str, BotConfig, MarketMaker]:
    global active_bot_id
    bid = bot_id or (data.get("bot_id") if isinstance(data, dict) else None) or active_bot_id
    if os.environ.get("AIR_ONLY") == "1" and bid != "biconomy":
        raise HTTPException(status_code=403, detail="AIR 전용 프로그램에서는 CTB 거래/API를 사용할 수 없습니다.")
    if bid not in bots:
        bid = active_bot_id if active_bot_id in bots else next(iter(bots.keys()))
    return bid, configs[bid], bots[bid]

# ── 바인딩 및 라우트 ──────────────────────────────
@app.get("/")
async def get_dashboard():
    path = get_resource_path("index.html")
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    if os.environ.get("AIR_ONLY") == "1":
        content = re.sub(r"\s*<button onclick=\"selectBot\('digifinex'\)[\s\S]*?</button>", "", content, count=1)
        content = content.replace("let currentBotId = 'digifinex';", "let currentBotId = 'biconomy';")
        content = content.replace("DigiFinex 내장 무중단 우회터널", "AIR 전용 거래 연결")
        content = content.replace("한국 통신사 차단 자동 우회 (외부 무료 VPN 불필요 · 끊김 0%)", "AIR 전용 서버 연결 상태")
    return HTMLResponse(content=content)

@app.get("/api/bots")
async def list_bots():
    items = []
    for bid, cfg in configs.items():
        mm = bots[bid]
        items.append({
            "bot_id": bid,
            "name": cfg.name or f"{cfg.exchange.upper()} ({cfg.symbol})",
            "exchange": cfg.exchange,
            "symbol": cfg.symbol,
            "base_asset": mm.get_base_asset_name(),
            "is_running": cfg.is_running,
            "usdt_total": getattr(mm, "usdt_total", mm.usdt_bal),
            "air_total": getattr(mm, "air_total", mm.air_bal),
            "last_status": mm.last_status
        })
    return {
        "active_bot_id": active_bot_id,
        "bots": items
    }

@app.post("/api/bots/select")
async def select_bot(data: dict):
    global active_bot_id
    bid = str(data.get("bot_id", "")).strip().lower()
    if bid not in bots:
        return {"status": "error", "message": f"존재하지 않는 봇 ID입니다: {bid}"}
    active_bot_id = bid
    return {"status": "success", "active_bot_id": active_bot_id}

@app.post("/api/bots/create")
async def create_bot(data: dict):
    global active_bot_id
    if os.environ.get("AIR_ONLY") == "1":
        return {"status": "error", "message": "AIR 전용 프로그램에서는 다른 코인 봇을 추가할 수 없습니다."}
    exchange = str(data.get("exchange", "digifinex")).strip().lower()
    symbol = str(data.get("symbol", "TOKEN_USDT")).strip().upper()
    raw_id = str(data.get("bot_id", "")).strip().lower()
    if not raw_id:
        raw_id = re.sub(r"[^a-z0-9_\-]", "_", f"{exchange}_{symbol.lower()}")
    if raw_id in bots:
        return {"status": "error", "message": f"이미 존재하는 봇 ID입니다: {raw_id}"}
    config_path = f"config_{raw_id}.json"
    cfg, mm = register_bot(raw_id, config_path, default_exchange=exchange, default_symbol=symbol, start_thread=True)
    cfg.exchange = exchange
    cfg.symbol = symbol
    cfg.name = data.get("name") or f"{exchange.upper()} ({symbol})"
    if data.get("api_key"):
        cfg.api_key = str(data["api_key"]).strip()
    if data.get("secret_key"):
        cfg.secret_key = str(data["secret_key"]).strip()
    cfg.save_config()
    mm.init_client()
    active_bot_id = raw_id
    return {"status": "success", "bot_id": raw_id, "active_bot_id": active_bot_id}

@app.get("/api/status")
async def get_status(bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id)
    return {
        "bot_id": bid,
        "bot_name": config.name or f"{config.exchange.upper()} ({config.symbol})",
        "exchange": config.exchange,
        "symbol": config.symbol,
        "base_asset": bot.get_base_asset_name(),
        "is_running": config.is_running,
        "btc_price": bot.current_btc_p,
        "target_price": config.target_price,
        "air_target": bot.target_mid,
        "vol_ratio": bot.vol_ratio,
        "usdt_bal": bot.usdt_bal,
        "usdt_total": getattr(bot, "usdt_total", bot.usdt_bal),
        "usdt_freeze": getattr(bot, "usdt_freeze", 0.0),
        "air_bal": bot.air_bal,
        "air_total": getattr(bot, "air_total", bot.air_bal),
        "air_freeze": getattr(bot, "air_freeze", 0.0),
        "last_status": bot.last_status,
        "beta": config.beta,
        "interval": config.interval,
        "uptime": int(time.time() - start_time),
        "auto_pause_enabled": config.auto_pause_enabled,
        "run_duration": config.run_duration,
        "pause_duration": config.pause_duration,
        "micro_range_enabled": config.micro_range_enabled,
        "micro_gap": config.micro_gap,
        "micro_width": config.micro_width,
        "price_oscillation_enabled": config.price_oscillation_enabled,
        "price_min": config.price_min,
        "price_max": config.price_max,
        "price_step": config.price_step,
        "tunnel": tunnel_mgr.get_status(),
        "bots": [
            {
                "bot_id": k,
                "name": c.name or f"{c.exchange.upper()} ({c.symbol})",
                "exchange": c.exchange,
                "symbol": c.symbol,
                "is_running": c.is_running
            }
            for k, c in configs.items()
        ]
    }

@app.get("/api/tunnel_status")
async def get_tunnel_status():
    return tunnel_mgr.get_status()

@app.post("/api/tunnel_refresh")
async def refresh_tunnel_status():
    tunnel_mgr.start_tunnel_process()
    tunnel_mgr.refresh_ips()
    return tunnel_mgr.get_status()

@app.post("/api/toggle")
async def toggle_bot(bot_id: str = Query(default=None), data: dict = {}):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    if bid in DISABLED_BOT_IDS:
        config.is_running = False
        config.user_stopped = True
        config.save_config()
        return {"bot_id": bid, "is_running": False, "message": "이 봇은 프로그램에서 비활성화되어 있습니다."}
    if "running" in data and data["running"] is not None:
        config.is_running = bool(data["running"])
    else:
        config.is_running = not config.is_running
    config.user_stopped = not config.is_running
    config.save_config()
    if config.is_running:
        bot.recovery_history = []
        bot.recovery_in_progress = False
    else:
        # 🛡️ [절대 매도 방치 금지] 사용자가 STOP을 누르는 즉시 잔여 매도 주문 전량 즉시 취소
        try:
            bot.cancel_all_sell_orders(config.symbol)
        except Exception as e:
            bot.log(f"⚠️ STOP 토글 시 매도 취소 예외: {e}")
    return {"bot_id": bid, "is_running": config.is_running}

@app.post("/api/manual_sweep")
async def manual_sweep(bot_id: str = Query(default=None), data: dict = {}):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    price = float(data.get("price", 0)) if data.get("price") else None
    amount_usdt = float(data.get("amount_usdt", 15.0))
    res = bot.execute_manual_sweep(sweep_price=price, usdt_amount=amount_usdt)
    return res

@app.post("/api/cancel_all")
async def cancel_all(bot_id: str = Query(default=None), data: dict = {}):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    count = bot.cancel_all_orders(config.symbol)
    balances = bot.get_balances()
    if balances:
        base_asset = bot.get_base_asset_name()
        bot.air_bal = float(balances.get(base_asset, {}).get("available", "0"))
        bot.usdt_bal = float(balances.get("USDT", {}).get("available", "0"))
    return {"status": "success", "bot_id": bid, "cancelled_count": count, "usdt_bal": bot.usdt_bal, "air_bal": bot.air_bal}

@app.post("/api/generate_grid")
async def generate_grid(bot_id: str = Query(default=None), data: dict = {}):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    center_price = float(data.get("center_price")) if data.get("center_price") else config.target_price
    levels = int(data.get("levels", 12))
    step = float(data.get("step", config.price_step or 0.04))
    amount = float(data.get("amount", 0.02))
    cancel_existing = bool(data.get("cancel_existing", True))
    min_price = float(data.get("min_price", config.price_min or 540.0))
    max_price = float(data.get("max_price", config.price_max or 541.0))
    organic = bool(data.get("organic", True))
    
    res = bot.generate_orderbook_grid(
        center_price=center_price,
        levels=levels,
        step=step,
        amount_per_order=amount,
        cancel_existing=cancel_existing,
        min_price=min_price,
        max_price=max_price,
        organic=organic
    )
    return res

@app.post("/api/rebuild_buy_walls")
async def rebuild_buy_walls(bot_id: str = Query(default=None)):
    """기존 매수벽만 제거하고 AIR 전용 10단계 매수벽을 다시 구성한다."""
    bid, config, bot = resolve_bot(bot_id=bot_id)
    if config.exchange.lower() != "biconomy":
        return {"status": "error", "message": "AIR 봇에서만 사용할 수 있습니다."}
    cancelled = 0
    for order in bot.get_open_orders(config.symbol):
        if str(order.get("side", "")).lower() == "buy":
            oid = str(order.get("id", ""))
            if oid:
                bot.cancel_order(oid, config.symbol)
                cancelled += 1
                time.sleep(0.08)
    bot.replenish_buy_walls_if_needed()
    return {"status": "success", "bot_id": bid, "cancelled_buy_orders": cancelled, "levels": 10, "amount_usdt_per_level": 3.0}

@app.get("/api/orderbook")
async def get_orderbook(bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id)
    ob = bot.get_orderbook(config.symbol)
    raw_bids = ob.get("bids", [])
    raw_asks = ob.get("asks", [])
    bids = sorted(raw_bids, key=lambda x: float(x[0]), reverse=True) if raw_bids else []
    asks = sorted(raw_asks, key=lambda x: float(x[0]), reverse=False) if raw_asks else []
    
    dec = 4 if (config.price_min >= 1.0 or (bids and float(bids[0][0]) >= 1.0)) else 8
    best_bid = float(bids[0][0]) if bids else 0.0

    # 🛡️ 외부 비정상 초고가 매도(예: 5000.0) 필터링
    max_valid_ask = float(config.price_max or 999999.0)
    if config.target_price and config.target_price >= 1.0:
        max_valid_ask = min(max_valid_ask, round(config.target_price + 2.0, dec))

    valid_asks = [a for a in asks if float(a[0]) <= max_valid_ask]
    if valid_asks:
        best_ask = float(valid_asks[0][0])
    elif asks and float(asks[0][0]) <= max_valid_ask:
        best_ask = float(asks[0][0])
    elif config.target_price and config.target_price > 0:
        best_ask = round(config.target_price + (0.05 if dec == 4 else 1e-7), dec)
    else:
        best_ask = float(asks[0][0]) if asks else 0.0

    spread = max(0.0, best_ask - best_bid) if (bids and best_ask > best_bid) else 0.0
    box_pad = 0.002 if dec == 4 else (config.price_max - config.price_min) * 0.005
    max_margin = 0.05 if dec == 4 else 0.0001
    margin = min(max_margin, max(10 ** (-dec), spread * 0.04))
    
    min_sweep = round(best_bid + margin, dec)
    max_sweep = round(best_ask - margin, dec)
    if config.price_min > 0 and config.price_max > 0:
        min_sweep = max(min_sweep, round(config.price_min + box_pad, dec))
        min_sweep = min(min_sweep, round(config.price_max - box_pad, dec))
        max_sweep = min(max_sweep, round(config.price_max - box_pad, dec))
        max_sweep = max(max_sweep, min_sweep)
    
    if min_sweep >= max_sweep:
        mid_sweep = round((min_sweep + max_sweep) / 2.0, dec)
    else:
        ref_mid = float(config.target_price or ((min_sweep + max_sweep) / 2.0))
        mid_sweep = round(max(min_sweep, min(ref_mid, max_sweep)), dec)
    return {
        "bot_id": bid,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread": spread,
        "min_sweep": min_sweep,
        "max_sweep": max_sweep,
        "mid_sweep": mid_sweep,
        "bids": bids[:25],
        "asks": asks[:25]
    }

@app.post("/api/config")
async def update_config(data: dict, bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    if "exchange" in data: config.exchange = str(data["exchange"]).lower()
    if "symbol" in data: config.symbol = str(data["symbol"])
    if "beta" in data: config.beta = float(data["beta"])
    if "interval" in data:
        config.interval = float(data["interval"])
        bot.log(f"⏱️ [거래빈도 설정] 거래빈도가 {config.interval}초 로 설정되었습니다.")
    if "target_price" in data:
        config.target_price = float(data["target_price"])
        bot.target_mid = config.target_price
        bot.organic_price = config.target_price
        bot.log(f"🎯 [기준가격 설정] 기준가격이 {config.target_price} USDT 로 설정되었습니다.")
    if "micro_range_enabled" in data:
        config.micro_range_enabled = bool(data["micro_range_enabled"])
    if "micro_gap" in data:
        config.micro_gap = float(data["micro_gap"])
    if "micro_width" in data:
        config.micro_width = float(data["micro_width"])
    if "price_oscillation_enabled" in data:
        config.price_oscillation_enabled = bool(data["price_oscillation_enabled"])
    if "price_min" in data:
        config.price_min = float(data["price_min"])
    if "price_max" in data:
        config.price_max = float(data["price_max"])
    if "price_step" in data:
        config.price_step = float(data["price_step"])
    if "auto_pause_enabled" in data:
        config.auto_pause_enabled = bool(data["auto_pause_enabled"])
    if "run_duration" in data:
        config.run_duration = int(data["run_duration"])
    if "pause_duration" in data:
        config.pause_duration = int(data["pause_duration"])
    config.name = f"{config.exchange.upper()} ({config.symbol})"
    config.save_config()
    bot.init_client()
    return {"status": "success", "bot_id": bid}

@app.get("/api/settings")
async def get_settings(bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id)
    return {
        "bot_id": bid,
        "name": config.name or f"{config.exchange.upper()} ({config.symbol})",
        "exchange": config.exchange,
        "symbol": config.symbol,
        "api_key": config.api_key or "",
        "secret_key": config.secret_key or "",
        "telegram_token": config.telegram_token or "",
        "telegram_chat_id": config.telegram_chat_id,
        "telegram_enabled": config.telegram_enabled,
        "target_price": config.target_price,
        "interval": getattr(config, "interval", 5.0),
        "micro_range_enabled": config.micro_range_enabled,
        "micro_gap": config.micro_gap,
        "micro_width": config.micro_width,
        "price_oscillation_enabled": config.price_oscillation_enabled,
        "price_min": config.price_min,
        "price_max": config.price_max,
        "price_step": config.price_step,
        "auto_pause_enabled": config.auto_pause_enabled,
        "run_duration": config.run_duration,
        "pause_duration": config.pause_duration
    }

@app.post("/api/settings")
async def save_settings(data: dict, bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    # 실제 키가 입력된 경우만 업데이트 (마스킹된 값 무시)
    if "exchange" in data: config.exchange = str(data["exchange"]).lower()
    if "symbol" in data: config.symbol = str(data["symbol"])
    if "api_key" in data and "*" not in data["api_key"]: config.api_key = data["api_key"]
    if "secret_key" in data and "*" not in data["secret_key"]: config.secret_key = data["secret_key"]
    if "telegram_token" in data and "*" not in data["telegram_token"]: config.telegram_token = data["telegram_token"]
    if "telegram_chat_id" in data: config.telegram_chat_id = data["telegram_chat_id"]
    if "telegram_enabled" in data: config.telegram_enabled = data["telegram_enabled"]
    if "interval" in data:
        config.interval = float(data["interval"])
        bot.log(f"⏱️ [거래빈도 설정] 거래빈도가 {config.interval}초 로 설정되었습니다.")
    if "target_price" in data:
        config.target_price = float(data["target_price"])
        bot.target_mid = config.target_price
        bot.organic_price = config.target_price
        bot.log(f"🎯 [기준가격 설정] 기준가격이 {config.target_price} USDT 로 설정되었습니다.")
    if "micro_range_enabled" in data:
        config.micro_range_enabled = bool(data["micro_range_enabled"])
    if "micro_gap" in data:
        config.micro_gap = float(data["micro_gap"])
    if "micro_width" in data:
        config.micro_width = float(data["micro_width"])
    if "price_oscillation_enabled" in data:
        config.price_oscillation_enabled = bool(data["price_oscillation_enabled"])
    if "price_min" in data:
        config.price_min = float(data["price_min"])
    if "price_max" in data:
        config.price_max = float(data["price_max"])
    if "price_step" in data:
        config.price_step = float(data["price_step"])
    if "auto_pause_enabled" in data:
        config.auto_pause_enabled = bool(data["auto_pause_enabled"])
    if "run_duration" in data:
        config.run_duration = int(data["run_duration"])
    if "pause_duration" in data:
        config.pause_duration = int(data["pause_duration"])
    
    config.name = f"{config.exchange.upper()} ({config.symbol})"
    config.save_config()
    bot.init_client()
    return {"status": "success", "bot_id": bid}

@app.post("/api/test_telegram")
async def test_telegram(bot_id: str = Query(default=None), data: dict = {}):
    bid, config, bot = resolve_bot(bot_id=bot_id, data=data)
    if not config.telegram_token or not config.telegram_chat_id:
        return {"status": "error", "message": "설정 정보가 부족합니다."}
    
    bot.send_telegram("🔔 테스트 메시지입니다. 연결이 확인되었습니다!")
    return {"status": "success"}

@app.get("/api/test_connection")
async def test_connection(bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id)
    if not config.api_key or not config.secret_key:
        return {
            "status": "error",
            "message": "API Key 또는 Secret Key가 설정되지 않았습니다. 키를 먼저 입력하고 저장해 주세요."
        }
    
    try:
        bot.init_client()
        balances = bot.get_balances()
        if not balances:
            return {
                "status": "error",
                "message": f"[{config.exchange.upper()}] 거래소 연동 실패! API Key/Secret이 올바른지, IP 화이트리스트가 적용되어 있는지 확인해 주세요."
            }
        
        base_asset = bot.get_base_asset_name()
        symbol = config.symbol
        orders = bot.get_open_orders(symbol)
        
        usdt_info = balances.get("USDT", {"available": "0", "freeze": "0"})
        base_info = balances.get(base_asset, {"available": "0", "freeze": "0"})
        
        usdt_avail = float(usdt_info.get("available", 0))
        usdt_freeze = float(usdt_info.get("freeze", 0))
        usdt_total = usdt_avail + usdt_freeze
        
        base_avail = float(base_info.get("available", 0))
        base_freeze = float(base_info.get("freeze", 0))
        base_total = base_avail + base_freeze
        
        buy_orders = []
        sell_orders = []
        for o in orders:
            side_str = str(o.get("side", "")).lower()
            order_item = {
                "id": str(o.get("id", "")),
                "price": float(o.get("price", 0)),
                "amount": float(o.get("amount", 0)),
                "side": "buy" if side_str in ["buy", "2", 2] else "sell"
            }
            if order_item["side"] == "buy":
                buy_orders.append(order_item)
            else:
                sell_orders.append(order_item)
                
        buy_orders.sort(key=lambda x: x["price"], reverse=True)
        sell_orders.sort(key=lambda x: x["price"])
        
        return {
            "status": "success",
            "bot_id": bid,
            "exchange": config.exchange,
            "symbol": symbol,
            "base_asset": base_asset,
            "usdt": {
                "available": usdt_avail,
                "freeze": usdt_freeze,
                "total": usdt_total
            },
            "token": {
                "name": base_asset,
                "available": base_avail,
                "freeze": base_freeze,
                "total": base_total
            },
            "orders": {
                "total_count": len(orders),
                "buy_count": len(buy_orders),
                "sell_count": len(sell_orders),
                "buy_orders": buy_orders,
                "sell_orders": sell_orders
            }
        }
    except Exception as e:
        return {
            "status": "error",
            "message": f"연동 검증 중 오류 발생: {str(e)}"
        }

@app.get("/api/logs")
async def get_logs(bot_id: str = Query(default=None)):
    bid, config, bot = resolve_bot(bot_id=bot_id)
    return {"bot_id": bid, "logs": config.logs[-50:]}

# ── 백그라운드 멀티 봇 가동 ───────────────────────────
def open_browser():
    """브라우저 자동 열기"""
    time.sleep(1.5) # 서버 부팅 대기
    webbrowser.open("http://localhost:8050")

def start_bot_watchdog():
    """
    15초 단위 무중단 봇 상태 모니터링 워치독:
    - 두 토큰(봇) 모두 15초마다 가동 상태 체크
    - 스레드 종료 시 즉각 스레드 재생성 및 재가동
    - 서킷 브레이커 상태: 10분(600초) 초과 시 즉각 서킷브레이커 해제 및 재가동
    - 어떤 이유로든 봇이 멈춰있는 경우(is_running == False, Standby, Stopped 등): 즉각 봇 재가동(resume_bot)
    """
    def _watchdog_loop():
        print("[Watchdog] 15초 단위 봇 상태 모니터링 워치독 가동 시작.")
        while True:
            try:
                time.sleep(15)
                now = time.time()
                for bid, mm in list(bots.items()):
                    if bid in DISABLED_BOT_IDS:
                        continue
                    cfg = configs.get(bid)
                    if not cfg:
                        continue
                    
                    # 1) 봇 백그라운드 스레드 생존 여부 점검
                    t = bot_threads.get(bid)
                    if t is None or not t.is_alive():
                        mm.log(f"⚠️ [워치독 감시] 봇 실행 스레드가 중지되어 즉각 재시작합니다. ({bid})")
                        new_t = threading.Thread(target=mm.run_mm_loop, daemon=True)
                        bot_threads[bid] = new_t
                        new_t.start()
                    
                    # 2) 서킷 브레이커 / 쿨다운 점검 (10분 초과 시 즉시 해제 및 재가동)
                    if getattr(mm, "recovery_in_progress", False):
                        rec_start = getattr(mm, "recovery_start_time", 0)
                        cd_sec = getattr(mm, "cooldown_sec", 600)
                        if (now - rec_start) >= cd_sec:
                            mm.log(f"⚡ [워치독 감시] 서킷 브레이커/쿨다운({cd_sec // 60}분) 경과 감지 -> 즉각 재가동합니다. ({bid})")
                            mm.resume_bot(f"서킷 브레이커 {cd_sec // 60}분 경과 워치독 재개")
                        continue

                    # 3) 사용자가 명시적으로 일시정지/중단(user_stopped)했거나 정지 상태인 경우 강제 재가동에서 제외
                    if getattr(cfg, "user_stopped", False) or not cfg.is_running:
                        continue

                    # 4) 10분(600초) 이상 무체결/교착 상태 감지 시 강제 재가동 및 호가망 복구
                    last_trade = getattr(mm, "last_trade_time", now)
                    if (now - last_trade) >= 600:
                        mm.log(f"⚡ [워치독 감시] 10분 이상 무체결({int(now - last_trade)}초 경과) 교착 상태 감지! 호가망 강제 초기화 및 즉각 재가동합니다. ({bid})")
                        mm.last_trade_time = now
                        mm.resume_bot("10분 무체결 교착 상태 워치독 자동 복구")
            except Exception as e:
                print(f"[Watchdog] 모니터링 루프 오류: {e}")

    t = threading.Thread(target=_watchdog_loop, daemon=True)
    t.start()

@app.on_event("startup")
async def startup_event():
    # 등록된 모든 봇을 각각의 독립 스레드에서 실행 (서로 간섭 없이 동시 가동 가능)
    for bid, mm in bots.items():
        if bid in DISABLED_BOT_IDS:
            mm.config.is_running = False
            mm.config.user_stopped = True
            mm.last_status = "Disabled"
            continue
        cfg = configs.get(bid)
        if cfg:
            if getattr(cfg, "user_stopped", False):
                cfg.is_running = False
                mm.last_status = "Stopped (Standby)"
            else:
                cfg.is_running = True
                mm.last_status = "Active"

        if bid not in bot_threads:
            t = threading.Thread(target=mm.run_mm_loop, daemon=True)
            bot_threads[bid] = t
            t.start()
    
    # 15초 단위 상시 봇 모니터링 및 자동 재가동 워치독 시작
    start_bot_watchdog()
    
    if os.environ.get("NO_BROWSER") != "1":
        threading.Thread(target=open_browser, daemon=True).start()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8050)
