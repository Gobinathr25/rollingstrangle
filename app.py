import os
import time
import csv
import threading
import requests
import socket
import webbrowser
import pandas as pd
import streamlit as st
from datetime import date, datetime
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, HTTPServer
from fyers_apiv3 import fyersModel
from fyers_apiv3.FyersWebsocket import data_ws

# --- CREDENTIALS CONFIGURATION ---
CLIENT_ID = "BA7YPKWB99-100" 
SECRET_KEY = "QCLMG4M9UH"
# Crucial: Ensure this matches the HTTP profile configured on your Fyers Dashboard
REDIRECT_URI = "http://127.0.0.1:5000/"

INDEX_MAP = {
    "NIFTY": {"sym": "NSE:NIFTY50-INDEX", "csv": "https://public.fyers.in/sym_details/NSE_FO.csv", "dist": 300, "h_dist": 700, "int": 50},
    "SENSEX": {"sym": "BSE:SENSEX-INDEX", "csv": "https://public.fyers.in/sym_details/BSE_FO.csv", "dist": 800, "h_dist": 1600, "int": 100}
}

LOG_FILE = "trading_execution_log.csv"
log_lock = threading.Lock()

def log_order_execution(index_name, symbol, qty, side, price, action_type):
    global log_lock
    file_exists = os.path.exists(LOG_FILE)
    with log_lock:
        with open(LOG_FILE, mode="a", newline="") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(["Timestamp", "Index", "Option Symbol", "Quantity", "Side", "Execution Price", "Action Type"])
            writer.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], index_name, symbol, qty, side, f"₹{price:.2f}", action_type])

# --- LOCAL NETWORK OAUTH INTERCEPTOR ---
captured_auth_code = None

class OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        global captured_auth_code
        self.send_response(200)
        self.send_header("Content-type", "text/html; charset=utf-8")  # Explicitly state UTF-8 encoding
        self.end_headers()
        
        query_components = parse_qs(urlparse(self.path).query)
        if "auth_code" in query_components:
            captured_auth_code = query_components["auth_code"][0]
            
            # FIXED: Removed the 'b' prefix and explicitly encoded via .encode('utf-8')
            self.wfile.write("<html><body style='font-family:sans-serif; text-align:center; margin-top:50px;'>".encode('utf-8'))
            self.wfile.write("<h2 style='color:#2ecc71;'>🚀 Verification Successful!</h2>".encode('utf-8'))
            self.wfile.write("<p>Fyers authorization code intercepted. You can close this browser tab now.</p>".encode('utf-8'))
            self.wfile.write("</body></html>".encode('utf-8'))
        else:
            self.wfile.write("Authorization parameter missing. Retry.".encode('utf-8'))

    def log_message(self, format, *args):
        return  # Suppress internal console logging junk

def run_temporary_oauth_server():
    """Spins up a light micro-server to catch incoming browser headers on port 5000."""
    server = HTTPServer(("127.0.0.1", 5000), OAuthCallbackHandler)
    while captured_auth_code is None:
        server.handle_request()
    server.server_close()

# --- INITIALIZE STATE MATRICES ---
if "ws_data" not in st.session_state:
    st.session_state.ws_data = {}
    st.session_state.market_data = {idx: {"ltp": 0.0, "st_up": 0.0, "st_low": 0.0, "lot": 0, "margin": 0.0} for idx in INDEX_MAP}
    st.session_state.positions = []
    st.session_state.order_history = []  
    st.session_state.active_signals = {idx: "HOLD" for idx in INDEX_MAP}
    st.session_state.authenticated = False
    st.session_state.access_token = ""

# --- APPLICATION FRAMEWORK LAYOUT ---
st.set_page_config(page_title="Enterprise Trading Terminal", layout="wide")
st.title("⚡ ENTERPRISE MULTI-INDEX TERMINAL")
st.caption(f"Audit Records: {LOG_FILE} | Workspace: Hands-Free OAuth Live Execution Engine")

# --- AUTHENTICATION AUTOMATION ENGINE ---
token_file = f"fyers_token_{date.today()}.txt"
if os.path.exists(token_file) and not st.session_state.authenticated:
    with open(token_file, 'r') as f:
        st.session_state.access_token = f.read().strip()
        st.session_state.authenticated = True

if not st.session_state.authenticated:
    st.info("🔐 INITIATING AUTOMATED HANDSHAKE LOGIN...")
    session = fyersModel.SessionModel(client_id=CLIENT_ID, secret_key=SECRET_KEY, redirect_uri=REDIRECT_URI, response_type="code", grant_type="authorization_code")
    auth_url = session.generate_authcode()
    
    # Start the temporary receiver thread immediately in the background
    oauth_thread = threading.Thread(target=run_temporary_oauth_server, daemon=True)
    oauth_thread.start()
    
    # Automatically command your operating system's default browser to open the login page
    webbrowser.open(auth_url)
    
    status_placeholder = st.empty()
    status_placeholder.warning("⏳ Awaiting login completion inside your external web browser window...")
    
    # Hold execution flow cleanly until background interceptor catches the incoming parameters
    while captured_auth_code is None:
        time.sleep(0.2)
        
    status_placeholder.success("🚀 Token detected! Verifying exchange keys with broker core...")
    
    try:
        session.set_token(captured_auth_code)
        st.session_state.access_token = session.generate_token()["access_token"]
        with open(token_file, 'w') as f: 
            f.write(st.session_state.access_token)
        st.session_state.authenticated = True
        st.rerun()
    except Exception as e:
        st.error(f"Authentication Block Failure: {e}")
        st.stop()

# --- REUSABLE SYSTEM TRADING ACTIONS ---
class WebTradingEngine:
    def __init__(self):
        self.fyers = fyersModel.FyersModel(client_id=CLIENT_ID, token=st.session_state.access_token, is_async=False)
        
    def sync_lots(self):
        for idx in INDEX_MAP:
            try:
                df = pd.read_csv(INDEX_MAP[idx]["csv"], header=None)
                search_key = "NIFTY" if idx == "NIFTY" else "SENSEX"
                filtered_df = df[df[9].astype(str) == search_key]
                st.session_state.market_data[idx]["lot"] = int(filtered_df.iloc[0][3])
            except:
                st.session_state.market_data[idx]["lot"] = 65 if idx == "NIFTY" else 20

    def get_live_broker_order_book(self):
        try:
            res = self.fyers.orderbook()
            if res.get("s") == "ok" and "orderBook" in res:
                orders = []
                for o in res["orderBook"]:
                    orders.append({
                        "Order Time": o.get("orderDateTime", "N/A"),
                        "Order ID": o.get("id", "N/A"),
                        "Symbol": o.get("symbol", "N/A"),
                        "Type": "LIMIT" if o.get("type") == 1 else "MARKET",
                        "Side": "BUY" if o.get("side") == 1 else "SELL",
                        "Qty": o.get("qty", 0),
                        "Price": f"₹{o.get('price', 0.0):.2f}",
                        "Status": str(o.get('statusMsg', 'UNKNOWN'))
                    })
                st.session_state.order_history = orders
        except:
            pass

    def calculate_live_margin(self, idx, hce, hpe, ce, pe, lot_qty):
        margin_payload = {
            "data": [
                {"symbol": hce, "qty": lot_qty, "side": 1, "type": 2, "productType": "MARGIN", "limitPrice": 0.0, "stopLoss": 0.0, "stopPrice": 0.0, "takeProfit": 0.0},
                {"symbol": hpe, "qty": lot_qty, "side": 1, "type": 2, "productType": "MARGIN", "limitPrice": 0.0, "stopLoss": 0.0, "stopPrice": 0.0, "takeProfit": 0.0},
                {"symbol": ce, "qty": lot_qty, "side": -1, "type": 2, "productType": "MARGIN", "limitPrice": 0.0, "stopLoss": 0.0, "stopPrice": 0.0, "takeProfit": 0.0},
                {"symbol": pe, "qty": lot_qty, "side": -1, "type": 2, "productType": "MARGIN", "limitPrice": 0.0, "stopLoss": 0.0, "stopPrice": 0.0, "takeProfit": 0.0}
            ]
        }
        headers = {'Authorization': f"{CLIENT_ID}:{st.session_state.access_token}", 'Content-Type': 'application/json'}
        try:
            res = requests.post("https://api-t1.fyers.in/api/v3/multiorder/margin", headers=headers, json=margin_payload).json()
            if res.get("s") == "ok": return float(res['data'].get('margin_total', 0.0))
            return 0.0
        except: 
            return 0.0

    def execute_hedged_basket(self, idx, spot):
        cfg = INDEX_MAP[idx]
        lot_qty = st.session_state.market_data[idx]["lot"]
        
        c_stk = round((spot + cfg["dist"]) / cfg["int"]) * cfg["int"]
        p_stk = round((spot - cfg["dist"]) / cfg["int"]) * cfg["int"]
        hc_stk = round((spot + cfg["h_dist"]) / cfg["int"]) * cfg["int"]
        hp_stk = round((spot - cfg["h_dist"]) / cfg["int"]) * cfg["int"]
        
        try:
            chain = self.fyers.optionchain(data={"symbol": cfg["sym"], "strikecount": 30})['data']['optionsChain']
            ce_sym = next(o['symbol'] for o in chain if o['strike_price'] == c_stk and o['option_type'] == 'CE')
            pe_sym = next(o['symbol'] for o in chain if o['strike_price'] == p_stk and o['option_type'] == 'PE')
            hce_sym = next(o['symbol'] for o in chain if o['strike_price'] == hc_stk and o['option_type'] == 'CE')
            hpe_sym = next(o['symbol'] for o in chain if o['strike_price'] == hp_stk and o['option_type'] == 'PE')
            
            st.session_state.market_data[idx]["margin"] = self.calculate_live_margin(idx, hce_sym, hpe_sym, ce_sym, pe_sym, lot_qty)

            order_legs = [
                {"symbol": hce_sym, "side": 1, "action": "HEDGE_BUY"},
                {"symbol": hpe_sym, "side": 1, "action": "HEDGE_BUY"},
                {"symbol": ce_sym, "side": -1, "action": "CORE_SELL"},
                {"symbol": pe_sym, "side": -1, "action": "CORE_SELL"}
            ]
            
            exec_time = datetime.now().strftime("%H:%M:%S")
            for leg in order_legs:
                payload = {"symbol": leg['symbol'], "qty": lot_qty, "type": 2, "side": leg['side'], "productType": "MARGIN", "limitPrice": 0.0, "stopLoss": 0.0}
                self.fyers.place_order(data=payload)
                log_order_execution(idx, leg['symbol'], lot_qty, leg['side'], spot, leg['action'])
                
                if leg['side'] == -1: 
                    sl_pld = {"symbol": leg['symbol'], "qty": lot_qty, "type": 3, "side": 1, "productType": "MARGIN", "stopPrice": spot * 1.5, "limitPrice": 0.0}
                    self.fyers.place_order(data=sl_pld)

                st.session_state.positions.append({"time": exec_time, "idx": idx, "sym": leg['symbol'], "qty": lot_qty if leg['side'] == 1 else -lot_qty, "entry": spot})
            
            self.get_live_broker_order_book()
        except:
            pass

    def check_signals(self):
        for idx in INDEX_MAP:
            spot = st.session_state.ws_data.get(INDEX_MAP[idx]["sym"], 0.0)
            if spot == 0.0: continue
            st_up = st.session_state.market_data[idx]["st_up"]
            st_low = st.session_state.market_data[idx]["st_low"]
            if st_up == 0.0 or st_low == 0.0: continue

            if spot >= st_up and st.session_state.active_signals[idx] != "ROLL_PUT_UP":
                self.execute_hedged_basket(idx, spot)
                st.session_state.active_signals[idx] = "ROLL_PUT_UP"
            elif spot <= st_low and st.session_state.active_signals[idx] != "ROLL_CALL_DOWN":
                self.execute_hedged_basket(idx, spot)
                st.session_state.active_signals[idx] = "ROLL_CALL_DOWN"

# --- DATA STREAM CONDUIT LAYER ---
def run_websocket(target_token):
    ws_token = f"{CLIENT_ID}:{target_token}"
    
    def on_msg(m):
        if isinstance(m, dict) and 'symbol' in m and 'ltp' in m:
            st.session_state.ws_data[m['symbol']] = float(m['ltp'])
        elif isinstance(m, list):
            for i in m:
                if 'symbol' in i and 'ltp' in i: 
                    st.session_state.ws_data[i['symbol']] = float(i['ltp'])

    ws = data_ws.FyersDataSocket(access_token=ws_token, log_path="", litemode=True, reconnect=True, on_message=on_msg)
    ws.connect()
    ws.subscribe(symbols=[INDEX_MAP[x]["sym"] for x in INDEX_MAP], data_type="SymbolUpdate")

if "engine" not in st.session_state:
    engine = WebTradingEngine()
    engine.sync_lots()
    engine.get_live_broker_order_book() 
    
    threading.Thread(target=run_websocket, args=(st.session_state.access_token,), daemon=True).start()
    st.session_state.engine = engine

# Run live strategy updates
st.session_state.engine.check_signals()

# --- STREAMLIT GRAPHICAL RENDERING ---
col1, col2 = st.columns([2, 1])

with col1:
    st.subheader("📊 DUAL-INDEX MONITORS")
    m_data = []
    for idx in INDEX_MAP:
        spot = st.session_state.ws_data.get(INDEX_MAP[idx]["sym"], 0.0)
        d = st.session_state.market_data[idx]
        m_data.append({
            "Index Segment": idx, "Lot Factor": d["lot"], 
            "Live Index LTP": f"₹{spot:,.2f}" if spot > 0 else "Streaming Ticks...",
            "SuperTrend Upper": f"₹{d['st_up']:.2f}", "SuperTrend Lower": f"₹{d['st_low']:.2f}", 
            "Required Basket Margin": f"₹{d['margin']:,.2f}" if d['margin'] > 0 else "Calculating..."
        })
    st.table(pd.DataFrame(m_data))

with col2:
    st.subheader("📋 REFRESH PANEL")
    if st.button("🔄 Sync Live Order Book"):
        st.session_state.engine.get_live_broker_order_book()
        st.success("Synchronized with Exchange Records!")

st.subheader("💼 ACTIVE HEDGED STRANGLE POSITIONS")
if len(st.session_state.positions) > 0:
    p_data = []
    total_mtm = 0.0
    for p in st.session_state.positions:
        ltp = st.session_state.ws_data.get(p["sym"], p["entry"])
        mtm = (ltp - p["entry"]) * p["qty"] if p["qty"] > 0 else (p["entry"] - ltp) * abs(p["qty"])
        total_mtm += mtm
        p_data.append({
            "Entry Time": p["time"], "Index": p["idx"], "Option Symbology": p["sym"],
            "Net Qty": p["qty"], "Execution Premium": f"₹{p['entry']:.2f}", "Current LTP": f"₹{ltp:.2f}", "Net MTM": f"₹{mtm:,.2f}"
        })
    st.table(pd.DataFrame(p_data))
    st.metric("COMBINED RUNNING P&L MTM", f"₹{total_mtm:,.2f}")
else:
    st.info("Awaiting algorithmic entry triggers to initiate iron condor positions.")

st.subheader("📜 BROKER ORDER BOOK & HISTORY")
if len(st.session_state.order_history) > 0:
    st.dataframe(pd.DataFrame(st.session_state.order_history), width="stretch")
else:
    st.info("No orders found in your broker terminal for the current trading session.")

time.sleep(1)
st.rerun()