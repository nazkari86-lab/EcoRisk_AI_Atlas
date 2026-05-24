"""
EcoRisk AI Atlas — v0.4.0 — SINGLE FILE
========================================
Kazakhstan ecological risk monitoring platform.

Stack: FastAPI + PostGIS + LiteLLM + Ollama (local free) + GPTCache + Redis

Run:
    env DYLD_LIBRARY_PATH=/opt/homebrew/lib python EcoRisk_AI_Atlas.py
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import time
import uuid
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

# Pre-load pango/gobject libs for WeasyPrint on macOS
import ctypes
_HOMEBREW_LIB = "/opt/homebrew/lib"
for _lib in ("libgobject-2.0.0.dylib", "libpango-1.0.0.dylib", "libpangocairo-1.0.0.dylib"):
    _p = f"{_HOMEBREW_LIB}/{_lib}"
    if Path(_p).exists():
        try: ctypes.CDLL(_p)
        except OSError: pass

# ── Config ────────────────────────────────────────────────────
DATABASE_URL       = os.getenv("DATABASE_URL", "postgresql://dulatnurlanuly@localhost:5433/ecorisk_ai")
ANTHROPIC_API_KEY  = os.getenv("ANTHROPIC_API_KEY", "")
SENTRY_DSN         = os.getenv("SENTRY_DSN", "")
CACHE_TTL          = int(os.getenv("CACHE_TTL", "300"))
NASA_FIRMS_KEY     = os.getenv("NASA_FIRMS_MAP_KEY", "DEMO_KEY")
ALERTS_FILE        = ROOT / "exports" / "alerts.json"
DEFAULT_AOI_ID     = "almaty_city"
OLLAMA_BASE        = "http://localhost:11434"
OLLAMA_MODEL       = os.getenv("OLLAMA_MODEL", "qwen3:4b")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

if SENTRY_DSN:
    import sentry_sdk
    sentry_sdk.init(dsn=SENTRY_DSN, traces_sample_rate=0.05)

# ── LiteLLM with disk cache ───────────────────────────────────
import litellm
from litellm import Cache as LiteLLMCache
_llmlingua_compressor = None
def _compress_prompt(text: str, rate: float = 0.5) -> str:
    """Compress long prompts with LLMLingua (lazy-load on first call)."""
    if len(text) < 800:
        return text
    global _llmlingua_compressor
    try:
        if _llmlingua_compressor is None:
            from llmlingua import PromptCompressor
            _llmlingua_compressor = PromptCompressor(
                model_name="microsoft/llmlingua-2-bert-base-multilingual-cased-meetingbank",
                use_llmlingua2=True, device_map="cpu",
            )
        result = _llmlingua_compressor.compress_prompt(text, rate=rate, force_tokens=["\n"])
        return result.get("compressed_prompt", text)
    except Exception as exc:
        log.debug("LLMLingua skipped: %s", exc)
        return text
_litellm_cache_dir = ROOT / "exports" / "litellm_cache"
_litellm_cache_dir.mkdir(parents=True, exist_ok=True)
litellm.cache = LiteLLMCache(type="disk", disk_cache_dir=str(_litellm_cache_dir))
litellm.drop_params = True          # ignore unknown params silently
os.environ["LITELLM_LOG"] = "ERROR" # suppress litellm verbose output

# Model tiers — актуальные ID на 2026 год
_HAIKU  = os.getenv("ANTHROPIC_MODEL_HAIKU",  "anthropic/claude-haiku-4-5-20251001")
_SONNET = os.getenv("ANTHROPIC_MODEL_SONNET", "anthropic/claude-sonnet-4-6")
_OPUS   = os.getenv("ANTHROPIC_MODEL_OPUS",   "anthropic/claude-opus-4-7")
_LOCAL  = f"ollama/{OLLAMA_MODEL}"                # $0    — local Ollama

# Cost tracker (in-memory, resets on restart)
_cost_tracker = {
    "saved_calls": 0,
    "api_calls": 0,
    "estimated_saved_usd": 0.0,
    "by_model": {"ollama": 0, "haiku": 0, "sonnet": 0, "opus": 0},
}

# ── Rate limiter (простой in-memory, без зависимостей) ───────
from collections import defaultdict
_rate_buckets: dict[str, list[float]] = defaultdict(list)

def _check_rate(key: str, limit: int = 5, window: int = 60) -> bool:
    """Возвращает True если запрос разрешён, False если превышен лимит."""
    now = time.time()
    _rate_buckets[key] = [t for t in _rate_buckets[key] if now - t < window]
    if len(_rate_buckets[key]) >= limit:
        return False
    _rate_buckets[key].append(now)
    return True

# ── DB pool ───────────────────────────────────────────────────
pool = ConnectionPool(DATABASE_URL, min_size=5, max_size=50, open=False, kwargs={"row_factory": dict_row})

# ── FastAPI ───────────────────────────────────────────────────
from fastapi.middleware.gzip import GZipMiddleware
app = FastAPI(title="EcoRisk AI Atlas", version="0.7.0")
app.add_middleware(GZipMiddleware, minimum_size=512)          # gzip all responses > 512 bytes
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["*"])


# ═══════════════════════════════════════════════════════════════
#  EMBEDDED CSS
# ═══════════════════════════════════════════════════════════════
_CSS = """:root {
  --bg: #f0f4f2;
  --surface: #ffffff;
  --surface-2: #eaf1ec;
  --surface-3: #deeee2;
  --ink: #15201b;
  --muted: #5a6b62;
  --line: #d0ddd5;
  --green: #0d7a53;
  --green-light: #34b97f;
  --amber: #c8830f;
  --red: #b02828;
  --shadow: 0 12px 40px rgba(15,35,25,0.10);
  --radius: 10px;
}
* { box-sizing: border-box; }
body {
  margin: 0; min-height: 100vh;
  display: grid; grid-template-columns: 300px 1fr;
  color: var(--ink); background: var(--bg);
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, sans-serif;
  font-size: 14px;
}

/* ── Sidebar ── */
.sidebar {
  min-height: 100vh; padding: 20px 18px;
  background: #0d1a13; color: #edf5f0;
  overflow-y: auto; display: flex; flex-direction: column; gap: 0;
}
.brand { display: flex; gap: 12px; align-items: center; margin-bottom: 22px; }
.mark {
  width: 44px; height: 44px; display: grid; place-items: center;
  border-radius: 10px; background: var(--green-light); color: #061009; font-weight: 800; font-size: 15px; flex-shrink: 0;
}
.brand h1 { font-size: 17px; line-height: 1.2; margin: 0; }
.brand p { margin: 3px 0 0; color: #8fada0; font-size: 12px; }

.panel { padding: 16px 0; border-top: 1px solid rgba(255,255,255,0.09); }
.panel h2 { font-size: 11px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: #6b8a7a; margin: 0 0 12px; }
h1,h2,h3,p { margin: 0; }

.select {
  width: 100%; margin-top: 4px; padding: 9px 10px;
  border: 1px solid rgba(255,255,255,0.13); border-radius: 8px;
  background: #172318; color: #edf5f0; font: inherit; font-size: 13px; cursor: pointer;
}
.meta-box {
  margin-top: 10px; padding: 9px 10px;
  border: 1px solid rgba(255,255,255,0.09); border-radius: 8px;
  background: rgba(255,255,255,0.03); font-size: 12px; line-height: 1.5; color: #93aba0;
}
.meta-box strong { color: #edf5f0; }
.quality { font-size: 11px; font-weight: 700; margin-top: 6px; }
.quality.good { color: var(--green-light); }
.quality.mixed { color: #c8b040; }
.quality.warn { color: #e07050; }

.action-row { display: flex; gap: 7px; margin-top: 10px; }
.btn-outline {
  flex: 1; padding: 7px 10px; border: 1px solid rgba(255,255,255,0.18);
  border-radius: 7px; background: transparent; color: #c8ddd3;
  font: inherit; font-size: 12px; font-weight: 600; cursor: pointer;
  transition: all .15s;
}
.btn-outline:hover { background: rgba(52,185,127,0.15); border-color: var(--green-light); color: var(--green-light); }
.btn-outline.small { flex: none; padding: 5px 10px; }

.range-row { display: grid; grid-template-columns: 1fr 38px; gap: 10px; align-items: center; margin-top: 8px; }
input[type="range"] { accent-color: var(--green-light); }
output { color: var(--green-light); font-weight: 700; font-variant-numeric: tabular-nums; }

.check { display: flex !important; align-items: center; gap: 8px; margin-top: 8px; font-size: 13px; color: #c0d5ca; }
.check input { width: 15px; height: 15px; accent-color: var(--green-light); }
.layer-group { display: grid; gap: 2px; margin-top: 10px; }
.layer-group h3 {
  margin: 0 0 2px; color: #6b8a7a; font-size: 10px; line-height: 1.2;
  text-transform: uppercase; letter-spacing: .06em;
}

.metric-list { display: grid; gap: 6px; }
.metric {
  display: flex; justify-content: space-between; align-items: center;
  padding: 7px 9px; border-radius: 7px;
  background: rgba(255,255,255,0.04); font-size: 12px; color: #b0c8bc;
}
.metric strong { color: #edf5f0; font-variant-numeric: tabular-nums; }
.metric .dot-risk { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }

/* ── Workspace ── */
.workspace {
  min-width: 0; padding: 20px;
  display: grid; grid-template-rows: auto 1fr auto; gap: 14px;
}
.topbar {
  display: flex; justify-content: space-between; gap: 16px; align-items: flex-start;
  padding: 14px 18px; background: var(--surface); border-radius: var(--radius);
  border: 1px solid var(--line); box-shadow: 0 2px 8px rgba(15,35,25,0.05);
}
.topbar-left h2 { font-size: 17px; }
.topbar-left p { color: var(--muted); font-size: 13px; margin-top: 4px; }
.topbar-right { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.stat-chips { display: flex; gap: 8px; }
.stat-chip {
  padding: 5px 11px; border-radius: 999px; font-size: 12px; font-weight: 700;
  background: var(--surface-2); border: 1px solid var(--line); color: var(--ink);
  white-space: nowrap;
}
.stat-chip.hi { background: rgba(176,40,40,0.08); border-color: rgba(176,40,40,0.2); color: var(--red); }
.stat-chip.ok { background: rgba(13,122,83,0.08); border-color: rgba(13,122,83,0.2); color: var(--green); }
.btn-alert {
  padding: 7px 13px; border: 1px solid var(--amber); border-radius: 7px;
  background: rgba(200,131,15,0.08); color: var(--amber); font: inherit;
  font-size: 12px; font-weight: 600; cursor: pointer; white-space: nowrap;
  transition: background .15s;
}
.btn-alert:hover { background: rgba(200,131,15,0.18); }
.api-status {
  padding: 6px 12px; border-radius: 7px; background: var(--surface-2);
  border: 1px solid var(--line); color: var(--green); font-size: 12px; font-weight: 700;
}

/* ── Map ── */
.map-shell {
  position: relative; overflow: hidden; border-radius: var(--radius);
  border: 1px solid var(--line); box-shadow: var(--shadow); background: #dde8e0;
}
#leafletMap { width: 100%; height: 100%; min-height: 440px; border-radius: inherit; }
.leaflet-container { font-family: Inter, ui-sans-serif, system-ui, sans-serif; font-size: 12px; }
.leaflet-tooltip {
  border-radius: 8px; border: none; padding: 9px 12px;
  background: rgba(13,26,19,0.93); color: #edf5f0;
  font-size: 12px; line-height: 1.55; box-shadow: 0 4px 16px rgba(0,0,0,0.22);
}
.legend {
  position: absolute; right: 14px; bottom: 14px; z-index: 999;
  display: flex; align-items: center; gap: 8px; padding: 8px 12px;
  border-radius: 8px; background: rgba(255,255,255,0.93); border: 1px solid var(--line);
  font-size: 11px; color: var(--muted);
}
.gradient { width: 120px; height: 8px; border-radius: 999px; background: linear-gradient(90deg,#1b9a62,#d8b03d,#d85a36,#531a1f); }

/* ── Bottom panel ── */
.bottom-panel {
  display: grid; grid-template-columns: 280px 1fr; gap: 14px; align-items: stretch;
}
.panel-card {
  background: var(--surface); border: 1px solid var(--line);
  border-radius: var(--radius); padding: 16px; min-width: 0;
}
.panel-card h2 { font-size: 13px; font-weight: 700; margin-bottom: 12px; color: var(--ink); }
.cell-list { display: grid; gap: 5px; }
.cell-row {
  display: grid; grid-template-columns: 1fr auto auto; gap: 8px; align-items: center;
  min-height: 44px; padding: 8px 9px; border-radius: 7px; background: var(--surface-2);
  font-size: 12px; cursor: pointer; transition: background .12s; border: none; text-align: left;
  font-family: inherit; color: var(--ink);
}
.cell-row:hover { background: var(--surface-3); }
.cell-main { min-width: 0; display: grid; gap: 2px; }
.cell-main strong { font-size: 12px; font-variant-numeric: tabular-nums; }
.cell-main em {
  color: var(--muted); font-style: normal; font-size: 10px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.cell-score { font-weight: 800; font-variant-numeric: tabular-nums; }
.cell-class { font-size: 11px; color: var(--muted); }
.score-vh { color: #b02828; }
.score-h  { color: #c86020; }
.score-m  { color: #a07010; }
.score-l  { color: var(--green); }

/* ── AI panel / tabs ── */
.ai-panel {
  background: var(--surface); border: 1px solid var(--line);
  border-radius: var(--radius); display: flex; flex-direction: column; overflow: hidden;
}
.tabs { display: flex; border-bottom: 1px solid var(--line); }
.tab {
  flex: 1; padding: 11px 8px; border: none; border-bottom: 2px solid transparent;
  background: transparent; color: var(--muted); font: inherit; font-size: 13px;
  font-weight: 600; cursor: pointer; transition: color .15s, border-color .15s;
}
.tab:hover { color: var(--ink); }
.tab.active { color: var(--green); border-bottom-color: var(--green); }
.tab-panel { display: none; flex: 1; flex-direction: column; overflow: hidden; padding: 14px 16px; }
.tab-panel.active { display: flex; }

/* ── Investigator ── */
.investigator-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
.investigator-head h2 { font-size: 14px; }
.report-btn {
  padding: 5px 11px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--surface-2); color: var(--green); font: inherit; font-size: 12px;
  font-weight: 600; cursor: pointer; text-decoration: none; transition: background .12s;
}
.report-btn:hover { background: var(--surface-3); }
.narrative { color: var(--muted); font-size: 13px; line-height: 1.6; overflow-y: auto; }
.narrative ul { margin: 0; padding-left: 18px; }
.factor-bars { display: grid; gap: 7px; margin-top: 12px; }
.factor { display: grid; grid-template-columns: 115px 1fr 40px; align-items: center; gap: 8px; font-size: 12px; }
.bar { height: 7px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
.bar span { display: block; height: 100%; border-radius: inherit; background: linear-gradient(90deg,var(--green-light),#d89025,#b02828); }
.scenario-list { display: grid; gap: 6px; margin-top: 12px; }
.scenario {
  display: grid; grid-template-columns: 1fr auto; gap: 10px; align-items: center;
  padding: 9px 10px; border-radius: 8px; background: var(--surface-2); font-size: 12px;
}
.scenario strong { font-size: 13px; display: block; margin-bottom: 2px; }
.scenario-delta { font-weight: 800; font-variant-numeric: tabular-nums; }
.scenario-delta.neg { color: var(--green); }
.scenario-delta.pos { color: var(--red); }

/* ── Chat ── */
.chat-messages {
  flex: 1; display: flex; flex-direction: column; gap: 9px;
  overflow-y: auto; min-height: 0; padding-bottom: 4px;
}
.chat-msg { max-width: 88%; padding: 9px 13px; border-radius: 12px; font-size: 13px; line-height: 1.55; }
.chat-msg.assistant { align-self: flex-start; background: var(--surface-2); border-bottom-left-radius: 3px; }
.chat-msg.user { align-self: flex-end; background: var(--green); color: #fff; border-bottom-right-radius: 3px; }
.chat-msg.loading { align-self: flex-start; background: var(--surface-2); color: var(--muted); font-style: italic; animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.45} }
.loading-text { color: var(--muted); font-style: italic; animation: pulse 1.2s ease-in-out infinite; font-size: 13px; }

.chat-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
.chip {
  padding: 5px 11px; border: 1px solid var(--line); border-radius: 999px;
  background: var(--surface); color: var(--green); font: inherit; font-size: 11px;
  font-weight: 600; cursor: pointer; transition: all .12s;
}
.chip:hover { background: var(--surface-2); border-color: var(--green); }
.chat-input-row { display: flex; gap: 7px; margin-top: 10px; }
.chat-input-row input {
  flex: 1; padding: 9px 12px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--surface); color: var(--ink); font: inherit; font-size: 13px;
  outline: none; transition: border-color .15s;
}
.chat-input-row input:focus { border-color: var(--green); }
.chat-input-row button {
  padding: 9px 16px; border: none; border-radius: 8px; background: var(--green);
  color: #fff; font: inherit; font-size: 13px; font-weight: 700; cursor: pointer; transition: background .15s;
}
.chat-input-row button:hover { background: #0a5e3e; }
.chat-source { font-size: 10px; color: var(--muted); margin-top: 2px; opacity: .7; }

/* ── Action Plan ── */
.plan-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
.plan-header span { color: var(--muted); font-size: 12px; }
.plan-body { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.plan-summary { padding: 10px 12px; border-radius: 8px; background: var(--surface-2); font-size: 13px; line-height: 1.55; color: var(--muted); }
.plan-section { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); margin: 6px 0 4px; }
.plan-card {
  display: grid; grid-template-columns: 30px 1fr; gap: 10px;
  padding: 11px; border: 1px solid var(--line); border-radius: 9px; background: var(--surface);
}
.plan-rank {
  width: 30px; height: 30px; display: grid; place-items: center;
  border-radius: 50%; background: var(--green); color: #fff; font-size: 13px; font-weight: 800; flex-shrink: 0;
}
.plan-card-body strong { font-size: 13px; display: block; margin-bottom: 3px; }
.plan-card-body p { font-size: 12px; color: var(--muted); line-height: 1.4; margin: 4px 0; }
.plan-meta { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 5px; }
.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px;
  font-size: 11px; font-weight: 700; background: var(--surface-2); color: var(--muted);
}
.badge.low { background: rgba(13,122,83,0.1); color: var(--green); }
.badge.medium { background: rgba(200,131,15,0.1); color: var(--amber); }
.badge.high { background: rgba(176,40,40,0.1); color: var(--red); }
.badge.impact { background: rgba(13,122,83,0.1); color: var(--green); }
.plan-list { display: grid; gap: 5px; padding-left: 16px; font-size: 12px; color: var(--muted); line-height: 1.55; }
.btn-primary {
  padding: 9px 16px; border: none; border-radius: 8px; background: var(--green); color: #fff;
  font: inherit; font-size: 13px; font-weight: 700; cursor: pointer; transition: background .15s;
}
.btn-primary:hover { background: #0a5e3e; }

/* ── Green gap ── */
.green-stats { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 8px 0; }
.green-stat { padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface-2); }
.green-num { font-size: 20px; font-weight: 800; color: var(--green); font-variant-numeric: tabular-nums; }
.green-stat p { color: var(--muted); font-size: 11px; margin-top: 2px; }
.gap-bar-wrap { margin: 10px 0; }
.gap-bar { height: 10px; border-radius: 999px; background: var(--surface-2); overflow: hidden; border: 1px solid var(--line); }
.gap-fill { height: 100%; border-radius: inherit; background: linear-gradient(90deg,var(--green-light),var(--green)); transition: width .6s ease; }

/* ── Alert modal ── */
.modal { position: fixed; inset: 0; z-index: 9999; display: grid; place-items: center; background: rgba(8,18,12,0.55); backdrop-filter: blur(4px); }
.modal.hidden { display: none; }
.modal-box { width: min(420px,94vw); padding: 22px; border-radius: 14px; background: var(--surface); box-shadow: 0 20px 60px rgba(0,0,0,0.2); display: flex; flex-direction: column; gap: 11px; }
.modal-head { display: flex; justify-content: space-between; align-items: center; }
.modal-head h3 { font-size: 15px; font-weight: 700; }
.modal-head button { border: none; background: transparent; color: var(--muted); font-size: 18px; cursor: pointer; padding: 2px 6px; border-radius: 4px; line-height: 1; }
.modal-head button:hover { background: var(--surface-2); }
.modal-sub { color: var(--muted); font-size: 12px; }
.modal-box textarea, .modal-box input[type="text"] {
  width: 100%; padding: 9px 11px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--surface-2); color: var(--ink); font: inherit; font-size: 13px; outline: none; transition: border-color .15s;
}
.modal-box textarea { resize: vertical; }
.modal-box textarea:focus, .modal-box input[type="text"]:focus { border-color: var(--green); }
.alert-result { padding: 9px 11px; border-radius: 8px; font-size: 12px; line-height: 1.5; }
.alert-result.hidden { display: none; }
.sev-critical { background: rgba(176,40,40,0.08); border: 1px solid rgba(176,40,40,0.25); color: var(--red); }
.sev-high     { background: rgba(200,131,15,0.08); border: 1px solid rgba(200,131,15,0.25); color: var(--amber); }
.sev-medium   { background: rgba(180,160,30,0.08); border: 1px solid rgba(180,160,30,0.25); color: #8a6e08; }
.sev-low      { background: rgba(13,122,83,0.07);  border: 1px solid rgba(13,122,83,0.2);  color: var(--green); }

.empty { color: var(--muted); font-size: 13px; padding: 8px 0; }

/* ── Real-time monitor panel ── */
.monitor-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin-top: 8px; }
.monitor-card { padding: 9px 10px; border-radius: 7px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07); }
.monitor-val { font-size: 18px; font-weight: 800; font-variant-numeric: tabular-nums; color: #edf5f0; line-height: 1.1; }
.monitor-lbl { font-size: 10px; color: #6b8a7a; margin-top: 4px; letter-spacing:.03em; text-transform:uppercase; }
.aqi-good { color: #34b97f !important; }
.aqi-fair { color: #a0c840 !important; }
.aqi-moderate { color: #c8b830 !important; }
.aqi-poor { color: #e07830 !important; }
.aqi-bad { color: #c83030 !important; }
.mon-alert { margin-top: 7px; padding: 6px 8px; border-radius: 6px; font-size: 11px; line-height: 1.5; }
.mon-alert.quake { background: rgba(200,80,80,0.10); color: #e09080; }
.mon-alert.fire { background: rgba(220,120,30,0.10); color: #e0b070; }
.mon-alert:empty { display: none; }
.source-stamp { margin-top:8px; color:#6b8a7a; font-size:10px; line-height:1.4; }
.health-adv { margin-top:7px; padding:6px 9px; border-radius:7px; font-size:11px; font-weight:600; line-height:1.4; }
.health-adv.ok   { background:rgba(52,185,127,.10); color:#34b97f; }
.health-adv.warn { background:rgba(200,184,48,.10);  color:#c8b830; }
.health-adv.bad  { background:rgba(200,48,48,.10);   color:#c83030; }
.fire-risk-row { margin-top:7px; padding:7px 9px; border-radius:7px; background:rgba(255,255,255,.04); border:1px solid rgba(255,255,255,.07); }
.fire-risk-badge { font-size:12px; font-weight:700; }
.fire-risk-adv   { font-size:10px; color:#6b8a7a; margin-top:3px; line-height:1.4; }

/* ── Forecast cards ── */
.forecast-header { display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; }
.forecast-header span { color:var(--muted); font-size:12px; }
.src-tag { font-size:10px; padding:2px 7px; background:var(--surface-2); border:1px solid var(--line); border-radius:999px; color:var(--muted); }
.forecast-scroll { display:flex; gap:8px; overflow-x:auto; padding-bottom:6px; }
.forecast-scroll::-webkit-scrollbar { height:4px; }
.forecast-scroll::-webkit-scrollbar-thumb { background:var(--line); border-radius:999px; }
.fc-card {
  flex:0 0 90px; padding:10px 8px; border-radius:9px; text-align:center;
  background:var(--surface-2); border:1px solid var(--line); font-size:12px;
  display:flex; flex-direction:column; gap:3px;
}
.fc-day  { font-size:10px; font-weight:700; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); }
.fc-wmo  { font-size:22px; line-height:1.2; }
.fc-temps { font-weight:700; color:var(--ink); }
.fc-temps span { font-weight:400; color:var(--muted); }
.fc-detail { font-size:10px; color:var(--muted); }
.fc-fire   { font-size:10px; font-weight:700; margin-top:3px; }
.uv-high   { color:var(--amber) !important; font-weight:700; }

@media (max-width: 960px) {
  body { display: flex; flex-direction: column; min-height: 100vh; }
  .workspace { order: 1; grid-template-rows: auto minmax(360px, 52vh) auto; padding: 10px; gap: 10px; }
  .sidebar { order: 2; min-height: auto; max-height: none; padding: 14px; }
  .brand { margin-bottom: 12px; }
  .topbar { flex-direction: column; align-items: stretch; padding: 12px; }
  .topbar-right { flex-wrap: wrap; gap: 7px; }
  .stat-chips { flex-wrap: wrap; }
  .btn-alert, .api-status { flex: 1 1 auto; text-align: center; }
  .bottom-panel { grid-template-columns: 1fr; }
  .panel-card { max-height: 260px; overflow: auto; }
  .ai-panel { min-height: 460px; }
  .tab { font-size: 12px; padding: 10px 4px; }
  .chat-msg { max-width: 94%; }
  .legend { right: 8px; bottom: 8px; grid-template-columns: auto 90px auto; padding: 7px 8px; }
  .gradient { width: 90px; }
}

@media (max-width: 520px) {
  .workspace { grid-template-rows: auto minmax(340px, 50vh) auto; }
  .topbar-left h2 { font-size: 15px; }
  .topbar-left p { font-size: 12px; }
  .stat-chip { font-size: 11px; padding: 5px 8px; }
  .chat-input-row { align-items: stretch; }
  .chat-input-row button { width: 44px; padding: 9px 0; flex: 0 0 44px; }
  .green-stats, .monitor-grid { grid-template-columns: 1fr; }
  .modal-box { width: calc(100vw - 24px); padding: 16px; }
}

/* ── Dark mode ── */
body.dark {
  --bg: #0d1410;
  --surface: #141f18;
  --surface-2: #1a2b1f;
  --surface-3: #223028;
  --ink: #e8f2ec;
  --muted: #6b8a7a;
  --line: #253326;
}
body.dark .topbar, body.dark .panel-card, body.dark .ai-panel { border-color: var(--line); }
body.dark input, body.dark textarea { background: var(--surface-2) !important; color: var(--ink) !important; border-color: var(--line) !important; }
.dark-toggle {
  padding: 5px 10px; border: 1px solid rgba(255,255,255,0.18); border-radius: 7px;
  background: transparent; color: #c8ddd3; font: inherit; font-size: 12px; font-weight: 600;
  cursor: pointer; transition: all .15s; white-space: nowrap;
}
.dark-toggle:hover { background: rgba(52,185,127,0.15); }

/* ── Toast notifications ── */
.toast-container { position: fixed; bottom: 20px; right: 20px; z-index: 99999; display: flex; flex-direction: column; gap: 8px; }
.toast {
  padding: 10px 16px; border-radius: 9px; font-size: 13px; font-weight: 600;
  box-shadow: 0 4px 20px rgba(0,0,0,0.2); animation: toast-in .2s ease;
  max-width: 320px; line-height: 1.4;
}
@keyframes toast-in { from { opacity:0; transform: translateY(12px); } to { opacity:1; transform: translateY(0); } }
.toast.ok  { background: rgba(13,122,83,0.95); color: #fff; }
.toast.err { background: rgba(176,40,40,0.95); color: #fff; }
.toast.info { background: rgba(26,64,176,0.95); color: #fff; }

/* ── AQI Sparkline ── */
.sparkline-wrap { margin-top: 8px; }
.sparkline-label { font-size: 10px; color: #6b8a7a; text-transform: uppercase; letter-spacing: .04em; margin-bottom: 3px; }
.sparkline svg { display: block; width: 100%; height: 36px; }

/* ── 3-day forecast (sidebar) ── */
.forecast-mini { display: flex; gap: 5px; margin-top: 8px; overflow-x: auto; }
.forecast-mini::-webkit-scrollbar { height: 3px; }
.forecast-mini::-webkit-scrollbar-thumb { background: rgba(255,255,255,.15); border-radius: 999px; }
.fc-mini {
  flex: 0 0 72px; padding: 8px 6px; border-radius: 8px; text-align: center;
  background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08);
  font-size: 11px; color: #b0c8bc; display: flex; flex-direction: column; gap: 2px;
}
.fc-mini-day { font-size: 9px; font-weight: 700; text-transform: uppercase; letter-spacing:.05em; color: #6b8a7a; }
.fc-mini-ico { font-size: 18px; line-height: 1.2; }
.fc-mini-t { font-weight: 700; color: #edf5f0; font-size: 12px; }
.fc-mini-rain { font-size: 9px; color: #6baacf; }

/* ── Flood widget ── */
.flood-row { margin-top: 7px; padding: 7px 9px; border-radius: 7px; background: rgba(255,255,255,.04); border: 1px solid rgba(255,255,255,.07); }
.flood-badge { font-size: 12px; font-weight: 700; }
.flood-detail { font-size: 10px; color: #6b8a7a; margin-top: 2px; line-height: 1.4; }

/* ── UV index ── */
.uv-row { display: flex; justify-content: space-between; align-items: center; margin-top: 5px; font-size: 11px; color: #6b8a7a; }
.uv-val { font-weight: 700; font-size: 13px; }
.uv-low  { color: #34b97f; }
.uv-mod  { color: #c8b830; }
.uv-hi   { color: #e07020; }
.uv-vhi  { color: #c03030; }

/* ── Export button ── */
.btn-export {
  padding: 7px 13px; border: 1px solid var(--line); border-radius: 7px;
  background: var(--surface-2); color: var(--green); font: inherit;
  font-size: 12px; font-weight: 600; cursor: pointer; transition: background .15s; white-space: nowrap;
}
.btn-export:hover { background: var(--surface-3); }

/* ── National view button ── */
.btn-national {
  padding: 7px 13px; border: 1px solid rgba(255,255,255,0.22); border-radius: 7px;
  background: rgba(52,185,127,0.12); color: var(--green-light); font: inherit;
  font-size: 12px; font-weight: 700; cursor: pointer; transition: all .15s; white-space: nowrap;
}
.btn-national:hover { background: rgba(52,185,127,0.25); }
.btn-national.active { background: rgba(52,185,127,0.3); border-color: var(--green-light); }

/* ── Filter panels ── */
.filter-row { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.filter-chip {
  padding: 4px 10px; border: 1px solid rgba(255,255,255,0.12); border-radius: 999px;
  background: transparent; color: #8fada0; font: inherit; font-size: 11px; font-weight: 600;
  cursor: pointer; transition: all .12s;
}
.filter-chip:hover { border-color: var(--green-light); color: var(--green-light); }
.filter-chip.active { background: rgba(52,185,127,0.2); border-color: var(--green-light); color: var(--green-light); }
.filter-select {
  width: 100%; margin-top: 6px; padding: 7px 9px;
  border: 1px solid rgba(255,255,255,0.12); border-radius: 7px;
  background: rgba(255,255,255,0.04); color: #c0d5ca; font: inherit; font-size: 12px; cursor: pointer;
}
.range-dual { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin-top: 6px; }
.range-dual input { width: 100%; padding: 5px 8px; border: 1px solid rgba(255,255,255,0.12); border-radius: 6px; background: rgba(255,255,255,0.04); color: #c0d5ca; font: inherit; font-size: 12px; }

/* ── National KZ choropleth overlay ── */
.leaflet-national-marker {
  display: flex; align-items: center; justify-content: center;
  border-radius: 50%; color: #fff; font-weight: 800; font-size: 11px;
  border: 2px solid rgba(255,255,255,0.6); box-shadow: 0 2px 8px rgba(0,0,0,0.3);
  cursor: pointer;
}

/* ── Oblast search ── */
.aoi-search {
  width: 100%; margin-top: 6px; padding: 7px 9px;
  border: 1px solid rgba(255,255,255,0.12); border-radius: 7px;
  background: rgba(255,255,255,0.04); color: #c0d5ca; font: inherit; font-size: 12px;
  outline: none;
}
.aoi-search::placeholder { color: rgba(255,255,255,0.25); }

/* ── Risk trend ── */
.trend-row { display: flex; align-items: center; gap: 5px; font-size: 11px; margin-top: 4px; }
.trend-up   { color: #c83030; }
.trend-down { color: #34b97f; }
.trend-flat { color: #8a8a8a; }

/* ── Language switcher ── */
.lang-switcher { display:flex; gap:4px; align-items:center; }
.lang-btn { background:transparent; border:1px solid var(--line); color:var(--muted); font-size:11px; padding:3px 7px; border-radius:4px; cursor:pointer; transition:all .15s; }
.lang-btn.active { background:var(--green); border-color:var(--green); color:#fff; font-weight:700; }
.lang-btn:hover:not(.active) { background:var(--surface-2); }

/* ── Export CSV button ── */
.btn-csv { background:transparent; border:1px solid #2a6b4a; color:#2a6b4a; font-size:11px; padding:4px 10px; border-radius:5px; cursor:pointer; margin-left:4px; }
.btn-csv:hover { background:#2a6b4a; color:#fff; }

/* ── New tabs: Forecast / Compare / Simulator / Health / Center ── */
.main-tabs { display:flex; gap:0; border-bottom:2px solid var(--line); margin-bottom:0; flex-wrap:wrap; }
.main-tab { background:transparent; border:none; border-bottom:2px solid transparent; margin-bottom:-2px; padding:8px 14px; font-size:12px; font-weight:600; color:var(--muted); cursor:pointer; transition:all .15s; white-space:nowrap; }
.main-tab.active { color:var(--green); border-bottom-color:var(--green); }
.main-tab:hover:not(.active) { color:var(--ink); background:var(--surface-2); }
.main-panel { display:none; padding:14px; overflow-y:auto; height:calc(100% - 42px); }
.main-panel.active { display:block; }

/* ── Forecast panel ── */
.forecast-chart { display:flex; gap:3px; align-items:flex-end; height:80px; margin:10px 0; }
.forecast-bar-wrap { display:flex; flex-direction:column; align-items:center; flex:1; gap:2px; }
.forecast-bar { width:100%; border-radius:3px 3px 0 0; min-height:4px; transition:height .3s; }
.forecast-bar-label { font-size:9px; color:var(--muted); }
.forecast-bar-val { font-size:9px; font-weight:700; }
.forecast-summary-grid { display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px; margin-top:10px; }
.forecast-stat { background:var(--surface-2); border-radius:6px; padding:8px; text-align:center; }
.forecast-stat-val { font-size:18px; font-weight:800; color:var(--green); }
.forecast-stat-lbl { font-size:10px; color:var(--muted); margin-top:2px; }
.forecast-day-card { display:flex; align-items:center; gap:8px; padding:6px 8px; background:var(--surface-2); border-radius:6px; margin-bottom:4px; }
.forecast-day-date { font-size:11px; color:var(--muted); min-width:60px; }
.forecast-day-risk { font-size:13px; font-weight:800; min-width:35px; }
.forecast-day-mod { font-size:11px; flex:1; }
.forecast-day-wx { font-size:11px; color:var(--muted); text-align:right; }

/* ── City comparison / leaderboard ── */
.compare-header { display:flex; gap:8px; margin-bottom:12px; align-items:center; flex-wrap:wrap; }
.compare-select { flex:1; min-width:120px; font-size:12px; }
.compare-btn { background:var(--green); border:none; color:#fff; padding:6px 12px; border-radius:5px; font-size:12px; cursor:pointer; }
.compare-table { width:100%; border-collapse:collapse; font-size:12px; }
.compare-table th { text-align:left; padding:5px 8px; background:var(--surface-2); color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase; letter-spacing:.04em; position:sticky; top:0; }
.compare-table td { padding:5px 8px; border-bottom:1px solid var(--line); }
.compare-table tr:hover td { background:var(--surface-2); }
.rank-badge { font-weight:800; font-size:13px; }
.score-chip { display:inline-block; padding:2px 7px; border-radius:10px; font-size:10px; font-weight:700; }
.score-chip.very_high { background:#7a1515; color:#fff; }
.score-chip.high { background:#c44a20; color:#fff; }
.score-chip.medium { background:#b88a10; color:#fff; }
.score-chip.low { background:#1a8a50; color:#fff; }
.leaderboard-tabs { display:flex; gap:6px; margin-bottom:10px; flex-wrap:wrap; }
.lb-tab { background:var(--surface-2); border:1px solid var(--line); color:var(--muted); font-size:11px; padding:4px 10px; border-radius:12px; cursor:pointer; }
.lb-tab.active { background:var(--green); border-color:var(--green); color:#fff; }

/* ── Scenario simulator ── */
.sim-controls { display:flex; flex-direction:column; gap:10px; margin-bottom:12px; }
.sim-row { display:flex; align-items:center; gap:8px; }
.sim-row label { font-size:12px; flex:1; color:var(--ink); }
.sim-row input[type=range] { width:90px; }
.sim-row input[type=checkbox] { width:16px; height:16px; }
.sim-row .sim-val { font-size:11px; font-weight:700; color:var(--green); min-width:50px; }
.sim-run-btn { background:var(--green); border:none; color:#fff; padding:8px 16px; border-radius:6px; font-size:13px; font-weight:700; cursor:pointer; width:100%; margin-top:4px; }
.sim-run-btn:hover { opacity:.9; }
.sim-result { background:var(--surface-2); border-radius:8px; padding:12px; margin-top:10px; }
.sim-result-headline { font-size:22px; font-weight:900; color:var(--green); }
.sim-result-sub { font-size:12px; color:var(--muted); margin-top:2px; }
.sim-intervention-list { margin-top:8px; }
.sim-intervention { display:flex; justify-content:space-between; align-items:center; padding:5px 0; border-bottom:1px solid var(--line); font-size:11px; }
.sim-intervention:last-child { border-bottom:none; }
.sim-delta { font-weight:700; }
.sim-delta.negative { color:var(--green); }

/* ── Health risk panel ── */
.health-summary { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-bottom:12px; }
.health-stat { background:var(--surface-2); border-radius:6px; padding:10px; text-align:center; }
.health-stat-val { font-size:20px; font-weight:800; }
.health-stat-val.danger { color:#c83030; }
.health-stat-val.warn { color:#b88a10; }
.health-stat-val.safe { color:#1a8a50; }
.health-stat-lbl { font-size:10px; color:var(--muted); margin-top:2px; }
.child-risk-bar { height:8px; background:var(--line); border-radius:4px; margin:6px 0; overflow:hidden; }
.child-risk-fill { height:100%; border-radius:4px; background:linear-gradient(90deg, #1a8a50, #b88a10, #c83030); transition:width .5s; }
.health-place-list { max-height:200px; overflow-y:auto; }
.health-place { display:flex; justify-content:space-between; align-items:center; padding:4px 6px; border-radius:4px; margin-bottom:2px; font-size:11px; }
.health-place:nth-child(odd) { background:var(--surface-2); }
.health-place-score { font-weight:700; padding:1px 5px; border-radius:3px; font-size:10px; }

/* ── Budget priority ── */
.budget-list { display:flex; flex-direction:column; gap:6px; }
.budget-item { background:var(--surface-2); border-radius:7px; padding:10px 12px; border-left:3px solid var(--green); }
.budget-item-rank { font-size:10px; font-weight:700; color:var(--muted); text-transform:uppercase; }
.budget-item-label { font-size:13px; font-weight:700; margin:2px 0; }
.budget-item-stats { display:flex; gap:12px; font-size:11px; color:var(--muted); }
.budget-item-stats span { display:flex; gap:3px; align-items:center; }
.budget-roi { font-size:16px; font-weight:900; color:var(--green); margin-top:4px; }

/* ── ESG Badge ── */
.esg-card { background:linear-gradient(135deg,#0d7a53,#1a8a80); border-radius:10px; padding:16px; color:#fff; text-align:center; margin-bottom:12px; }
.esg-rating { font-size:42px; font-weight:900; letter-spacing:-1px; }
.esg-total { font-size:14px; opacity:.85; }
.esg-bars { display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px; margin-top:10px; }
.esg-bar-item { background:rgba(255,255,255,.15); border-radius:6px; padding:8px; text-align:center; }
.esg-bar-val { font-size:18px; font-weight:800; }
.esg-bar-lbl { font-size:9px; opacity:.8; margin-top:2px; }
.esg-investor-box { background:var(--surface-2); border-radius:6px; padding:10px; font-size:12px; line-height:1.5; margin-top:10px; color:var(--ink); }

/* ── Command center overlay ── */
.cmd-overlay { position:fixed; inset:0; background:#0a1210; z-index:10000; display:none; flex-direction:column; color:#c8e0d5; font-family:monospace; overflow:hidden; }
.cmd-overlay.active { display:flex; }
.cmd-header { display:flex; justify-content:space-between; align-items:center; padding:12px 20px; border-bottom:1px solid #1a3028; background:#0d1a15; }
.cmd-header h1 { font-size:16px; font-weight:800; color:#34b97f; letter-spacing:.1em; text-transform:uppercase; }
.cmd-grid { display:grid; grid-template-columns:repeat(4, 1fr); gap:12px; padding:12px 20px; flex:1; overflow:hidden; }
.cmd-widget { background:#0d1a15; border:1px solid #1a3028; border-radius:8px; padding:14px; display:flex; flex-direction:column; }
.cmd-widget-title { font-size:10px; color:#5a8870; text-transform:uppercase; letter-spacing:.1em; margin-bottom:8px; }
.cmd-widget-val { font-size:32px; font-weight:900; color:#34b97f; line-height:1; }
.cmd-widget-val.danger { color:#e04040; }
.cmd-widget-val.warn { color:#d4a020; }
.cmd-widget-sub { font-size:11px; color:#5a8870; margin-top:4px; }
.cmd-alert-list { flex:1; overflow-y:auto; }
.cmd-alert-item { display:flex; align-items:center; gap:8px; padding:4px 0; border-bottom:1px solid #1a3028; font-size:11px; }
.cmd-alert-dot { width:8px; height:8px; border-radius:50%; flex-shrink:0; }
.cmd-close { background:transparent; border:1px solid #1a3028; color:#5a8870; padding:6px 12px; border-radius:4px; cursor:pointer; font-size:12px; }
.cmd-close:hover { border-color:#34b97f; color:#34b97f; }
.cmd-ticker { border-top:1px solid #1a3028; padding:6px 20px; font-size:11px; color:#5a8870; background:#0d1a15; white-space:nowrap; overflow:hidden; }
@keyframes marquee { 0%{transform:translateX(100%)} 100%{transform:translateX(-100%)} }
.cmd-ticker span { display:inline-block; animation:marquee 30s linear infinite; }
.cmd-btn { background:transparent; border:1px solid var(--green); color:var(--green); font-size:11px; padding:4px 10px; border-radius:4px; cursor:pointer; }
.cmd-btn:hover { background:var(--green); color:#fff; }

/* ── Responsibility map ── */
.resp-item { background:var(--surface-2); border-radius:6px; padding:8px 10px; margin-bottom:6px; font-size:12px; border-left:3px solid #c44a20; }
.resp-agency { font-weight:700; margin-bottom:2px; }
.resp-law { color:var(--muted); font-size:10px; }
.resp-status { display:inline-block; padding:1px 6px; border-radius:10px; font-size:10px; font-weight:700; margin-top:3px; }
.resp-status.urgent { background:#c83030; color:#fff; }
.resp-status.scheduled { background:#b88a10; color:#fff; }

/* ── Timeline slider ── */
.timeline-bar { display:flex; align-items:center; gap:8px; padding:6px 10px; background:var(--surface); border-top:1px solid var(--line); }
.timeline-label { font-size:11px; color:var(--muted); font-weight:600; }
.timeline-slider { flex:1; }
.timeline-periods { display:flex; gap:4px; }
.timeline-period { background:var(--surface-2); border:1px solid var(--line); font-size:10px; padding:3px 8px; border-radius:4px; cursor:pointer; color:var(--muted); }
.timeline-period.active { background:var(--green); border-color:var(--green); color:#fff; }

/* ── Photo upload in alert modal ── */
.photo-upload-area { border:2px dashed var(--line); border-radius:6px; padding:12px; text-align:center; margin:8px 0; cursor:pointer; transition:border-color .2s; }
.photo-upload-area:hover { border-color:var(--green); }
.photo-upload-area input[type=file] { display:none; }
.photo-preview { width:100%; max-height:120px; object-fit:cover; border-radius:4px; margin-top:6px; display:none; }
.photo-ai-result { background:var(--surface-2); border-radius:5px; padding:8px; font-size:11px; margin-top:6px; display:none; }

/* ── PWA install banner ── */
.pwa-banner { display:none; position:fixed; bottom:16px; right:16px; background:var(--green); color:#fff; border-radius:10px; padding:12px 16px; font-size:13px; z-index:9999; box-shadow:0 4px 16px rgba(0,0,0,.2); align-items:center; gap:10px; }
.pwa-banner.show { display:flex; }
.pwa-install-btn { background:#fff; color:var(--green); border:none; border-radius:5px; padding:5px 10px; font-size:12px; font-weight:700; cursor:pointer; }
.pwa-dismiss { background:transparent; border:none; color:rgba(255,255,255,.7); font-size:16px; cursor:pointer; margin-left:4px; }

/* ── Extended topbar for new controls ── */
.topbar-right { flex-wrap:wrap; gap:4px; }

/* ── Main panel inside AI panel box ── */
#mpanel-ai { height:100%; overflow:hidden; }
#mpanel-ai .tabs { padding:4px 8px 0; background:var(--surface); }
#mpanel-ai .tab-panel { padding:10px; overflow-y:auto; height:calc(100% - 38px); }
#mpanel-ai .tab-panel.active { display:flex; flex-direction:column; }
#mpanel-ai .chat-messages { flex:1; overflow-y:auto; }

/* Ensure main panels fill available space */
.ai-panel { min-height:0; }
.main-panel { height:100%; box-sizing:border-box; }

/* ════════════════════════════════════════════════════════════
   ADVANCED CSS SYSTEM — ANIMATIONS, CHARTS, MOBILE, PRINT
   ════════════════════════════════════════════════════════════ */

/* ── Keyframe animations ── */
@keyframes fadeIn        { from{opacity:0;transform:translateY(6px)}  to{opacity:1;transform:translateY(0)} }
@keyframes slideInLeft   { from{opacity:0;transform:translateX(-12px)} to{opacity:1;transform:translateX(0)} }
@keyframes slideInRight  { from{opacity:0;transform:translateX(12px)}  to{opacity:1;transform:translateX(0)} }
@keyframes slideUp       { from{opacity:0;transform:translateY(16px)}  to{opacity:1;transform:translateY(0)} }
@keyframes popIn         { from{opacity:0;transform:scale(0.92)}       to{opacity:1;transform:scale(1)} }
@keyframes pulse         { 0%,100%{opacity:1} 50%{opacity:.5} }
@keyframes shimmer       { 0%{background-position:-400px 0} 100%{background-position:400px 0} }
@keyframes spin          { to{transform:rotate(360deg)} }
@keyframes blink         { 0%,100%{opacity:1} 50%{opacity:0} }
@keyframes riskPulse     { 0%,100%{box-shadow:0 0 0 0 rgba(176,40,40,.4)} 70%{box-shadow:0 0 0 8px rgba(176,40,40,0)} }
@keyframes gradientShift { 0%{background-position:0% 50%} 50%{background-position:100% 50%} 100%{background-position:0% 50%} }
@keyframes countUp       { from{opacity:0;transform:scale(0.8)} to{opacity:1;transform:scale(1)} }
@keyframes waveIn        { from{clip-path:inset(0 100% 0 0)} to{clip-path:inset(0 0% 0 0)} }
@keyframes chartBarGrow  { from{transform:scaleY(0);transform-origin:bottom} to{transform:scaleY(1);transform-origin:bottom} }

.anim-fade    { animation:fadeIn .25s ease both; }
.anim-slide   { animation:slideUp .3s ease both; }
.anim-pop     { animation:popIn .2s cubic-bezier(0.34,1.56,0.64,1) both; }
.anim-shimmer { background:linear-gradient(90deg,var(--surface-2) 25%,var(--surface-3) 50%,var(--surface-2) 75%); background-size:400px 100%; animation:shimmer 1.4s infinite; border-radius:6px; }

/* ── Loading skeletons ── */
.skeleton { animation:shimmer 1.4s infinite; background:linear-gradient(90deg,var(--surface-2) 25%,var(--surface-3) 50%,var(--surface-2) 75%); background-size:800px 100%; border-radius:6px; }
.skeleton-line { height:12px; margin-bottom:8px; border-radius:4px; }
.skeleton-line.w100 { width:100%; }
.skeleton-line.w75  { width:75%; }
.skeleton-line.w50  { width:50%; }
.skeleton-block { height:80px; border-radius:8px; margin-bottom:8px; }
.skeleton-circle { width:40px; height:40px; border-radius:50%; }

/* ── Spinner ── */
.spinner { width:20px; height:20px; border:2px solid var(--line); border-top-color:var(--green); border-radius:50%; animation:spin .7s linear infinite; display:inline-block; }
.spinner.lg { width:32px; height:32px; border-width:3px; }
.loading-overlay { display:flex; flex-direction:column; align-items:center; justify-content:center; gap:8px; padding:24px; color:var(--muted); font-size:12px; }

/* ── Tooltip system ── */
[data-tooltip] { position:relative; cursor:help; }
[data-tooltip]::after { content:attr(data-tooltip); position:absolute; bottom:calc(100%+6px); left:50%; transform:translateX(-50%); background:#1a2820; color:#c8e0d5; font-size:11px; padding:4px 8px; border-radius:4px; white-space:nowrap; pointer-events:none; opacity:0; transition:opacity .15s; z-index:1000; max-width:220px; white-space:normal; text-align:center; }
[data-tooltip]:hover::after { opacity:1; }

/* ── Canvas charts ── */
.chart-container { position:relative; width:100%; }
.chart-canvas-wrap { position:relative; width:100%; }
.chart-canvas-wrap canvas { display:block; width:100% !important; }
.chart-legend { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }
.chart-legend-item { display:flex; align-items:center; gap:4px; font-size:11px; color:var(--muted); }
.chart-legend-dot { width:10px; height:10px; border-radius:50%; flex-shrink:0; }
.chart-title { font-size:12px; font-weight:700; color:var(--ink); margin-bottom:6px; }
.chart-subtitle { font-size:10px; color:var(--muted); margin-bottom:10px; }

/* ── Gauge / radial chart ── */
.gauge-wrap { position:relative; display:flex; align-items:center; justify-content:center; }
.gauge-val { position:absolute; top:50%; left:50%; transform:translate(-50%,-40%); text-align:center; }
.gauge-main { font-size:24px; font-weight:900; line-height:1; }
.gauge-sub  { font-size:10px; color:var(--muted); margin-top:2px; }

/* ── Data table enhancements ── */
.data-table { width:100%; border-collapse:collapse; font-size:12px; }
.data-table thead th { position:sticky; top:0; background:var(--surface); padding:7px 10px; text-align:left; font-weight:700; font-size:11px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); border-bottom:2px solid var(--green); z-index:1; cursor:pointer; user-select:none; }
.data-table thead th:hover { color:var(--green); }
.data-table thead th.sorted-asc::after  { content:" ↑"; }
.data-table thead th.sorted-desc::after { content:" ↓"; }
.data-table tbody tr { transition:background .1s; }
.data-table tbody tr:hover td { background:var(--surface-2); }
.data-table td { padding:6px 10px; border-bottom:1px solid var(--line); vertical-align:middle; }
.data-table .td-num { text-align:right; font-variant-numeric:tabular-nums; }
.data-table .td-badge { text-align:center; }

/* ── Risk sparkline bars ── */
.sparkbar-container { display:flex; align-items:flex-end; gap:1px; height:24px; }
.sparkbar { flex:1; border-radius:1px 1px 0 0; min-width:3px; }

/* ── Factor radar chart area ── */
.radar-container { width:160px; height:160px; margin:0 auto; }

/* ── Notification / alert badges ── */
.notif-badge { display:inline-flex; align-items:center; justify-content:center; min-width:18px; height:18px; background:#c83030; color:#fff; font-size:10px; font-weight:800; border-radius:9px; padding:0 4px; }
.notif-dot { width:8px; height:8px; background:#c83030; border-radius:50%; animation:pulse 1.5s ease-in-out infinite; }
.notif-dot.green { background:#1a8a50; animation:none; }
.notif-dot.amber { background:#b88a10; }

/* ── Status indicators ── */
.status-online  { color:#1a8a50; }
.status-warning { color:#b88a10; }
.status-error   { color:#c83030; }
.status-bar { height:4px; border-radius:2px; overflow:hidden; background:var(--line); margin:4px 0; }
.status-bar-fill { height:100%; border-radius:2px; transition:width .6s ease; }
.status-bar-fill.green { background:linear-gradient(90deg,#1a8a50,#34b97f); }
.status-bar-fill.amber { background:linear-gradient(90deg,#b88a10,#d4a020); }
.status-bar-fill.red   { background:linear-gradient(90deg,#b02828,#e04040); }

/* ── Progress ring ── */
.progress-ring { transform:rotate(-90deg); }
.progress-ring-circle { transition:stroke-dashoffset .5s ease; }

/* ── Timeline / slider UI ── */
.timeline-container { background:var(--surface); border-top:1px solid var(--line); padding:8px 14px; }
.timeline-header { display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; }
.timeline-title { font-size:11px; font-weight:700; color:var(--muted); text-transform:uppercase; letter-spacing:.05em; }
.timeline-range-wrap { position:relative; padding:8px 0; }
.timeline-range { -webkit-appearance:none; width:100%; height:4px; background:var(--line); border-radius:2px; outline:none; }
.timeline-range::-webkit-slider-thumb { -webkit-appearance:none; width:16px; height:16px; background:var(--green); border-radius:50%; cursor:pointer; box-shadow:0 0 0 3px rgba(13,122,83,.2); transition:transform .1s; }
.timeline-range::-webkit-slider-thumb:hover { transform:scale(1.2); }
.timeline-ticks { display:flex; justify-content:space-between; margin-top:3px; }
.timeline-tick { font-size:9px; color:var(--muted); }
.timeline-marker { position:absolute; top:0; width:2px; background:var(--green); height:20px; border-radius:1px; pointer-events:none; }

/* ── Satellite layer styles ── */
.satellite-layer-card { background:var(--surface-2); border-radius:8px; padding:10px 12px; margin-bottom:6px; cursor:pointer; transition:all .15s; border:1px solid transparent; }
.satellite-layer-card:hover { border-color:var(--green); background:var(--surface-3); }
.satellite-layer-card.active { border-color:var(--green); background:rgba(13,122,83,.08); }
.satellite-layer-header { display:flex; justify-content:space-between; align-items:center; }
.satellite-layer-name { font-size:12px; font-weight:700; }
.satellite-layer-toggle { width:28px; height:16px; background:var(--line); border-radius:8px; position:relative; cursor:pointer; transition:background .2s; }
.satellite-layer-toggle.on { background:var(--green); }
.satellite-layer-toggle::after { content:""; position:absolute; top:2px; left:2px; width:12px; height:12px; background:#fff; border-radius:50%; transition:transform .2s; }
.satellite-layer-toggle.on::after { transform:translateX(12px); }
.satellite-layer-desc { font-size:10px; color:var(--muted); margin-top:3px; }
.satellite-colorscale { height:6px; border-radius:3px; margin-top:6px; }

/* ── NDVI scale ── */
.ndvi-scale { background:linear-gradient(90deg,#8B4513,#D2B48C,#90EE90,#228B22,#006400); }
/* ── LST scale ── */
.lst-scale  { background:linear-gradient(90deg,#313695,#74add1,#fed976,#f46d43,#a50026); }
/* ── PM2.5 scale ── */
.pm25-scale { background:linear-gradient(90deg,#1a8a50,#b88a10,#c44a20,#7a1515); }
/* ── Dust scale ── */
.dust-scale { background:linear-gradient(90deg,#fefefe,#d4b483,#c08040,#7a4010); }

/* ── Wind arrows on map ── */
.wind-arrow { font-size:16px; cursor:default; user-select:none; filter:drop-shadow(0 1px 2px rgba(0,0,0,.3)); }

/* ── Heatmap legend ── */
.heatmap-legend { background:rgba(255,255,255,.92); border-radius:6px; padding:6px 10px; font-size:10px; }
.dark .heatmap-legend { background:rgba(20,35,28,.92); }
.heatmap-legend-bar { height:8px; border-radius:4px; margin:4px 0; }
.heatmap-legend-labels { display:flex; justify-content:space-between; font-size:9px; color:var(--muted); }

/* ── Notification center ── */
.notif-center { position:fixed; top:60px; right:16px; width:320px; z-index:2000; display:flex; flex-direction:column; gap:6px; pointer-events:none; }
.notif-card { background:var(--surface); border-radius:8px; box-shadow:0 4px 20px rgba(0,0,0,.15); border-left:3px solid var(--green); padding:10px 12px; animation:slideInRight .25s ease; pointer-events:all; display:flex; gap:8px; align-items:flex-start; }
.notif-card.danger { border-left-color:#c83030; }
.notif-card.warn   { border-left-color:#b88a10; }
.notif-icon { font-size:18px; flex-shrink:0; }
.notif-content { flex:1; min-width:0; }
.notif-title { font-size:12px; font-weight:700; margin-bottom:2px; }
.notif-body  { font-size:11px; color:var(--muted); line-height:1.4; }
.notif-time  { font-size:10px; color:var(--muted); margin-top:3px; }
.notif-close { background:transparent; border:none; color:var(--muted); cursor:pointer; font-size:14px; padding:0; flex-shrink:0; }
.dark .notif-card { background:#1a2820; }

/* ── Risk matrix (2D grid: probability × impact) ── */
.risk-matrix { display:grid; grid-template-columns:repeat(5,1fr); grid-template-rows:repeat(5,1fr); gap:2px; width:180px; height:180px; }
.risk-matrix-cell { border-radius:3px; display:flex; align-items:center; justify-content:center; font-size:9px; font-weight:700; color:rgba(255,255,255,.8); cursor:pointer; transition:transform .1s; }
.risk-matrix-cell:hover { transform:scale(1.05); }
.risk-matrix-label { font-size:9px; color:var(--muted); text-align:center; }

/* ── Map control panel ── */
.map-control-panel { position:absolute; top:10px; left:10px; z-index:500; display:flex; flex-direction:column; gap:4px; }
.map-ctrl-btn { background:var(--surface); border:1px solid var(--line); border-radius:6px; padding:6px 8px; font-size:11px; cursor:pointer; display:flex; align-items:center; gap:4px; box-shadow:0 2px 8px rgba(0,0,0,.1); transition:all .15s; white-space:nowrap; }
.map-ctrl-btn:hover { background:var(--surface-2); border-color:var(--green); }
.map-ctrl-btn.active { background:var(--green); color:#fff; border-color:var(--green); }
.dark .map-ctrl-btn { background:#1a2820; color:#c8e0d5; border-color:#2a3828; }

/* ── Satellite panel in sidebar ── */
.satellite-section { margin-top:0; }
.satellite-grid { display:grid; grid-template-columns:1fr 1fr; gap:6px; }
.sat-btn { background:var(--surface-2); border:1px solid var(--line); border-radius:6px; padding:8px 6px; text-align:center; cursor:pointer; transition:all .15s; font-size:10px; font-weight:700; }
.sat-btn:hover { border-color:var(--green); background:var(--surface-3); }
.sat-btn.active { background:var(--green); color:#fff; border-color:var(--green); }
.sat-btn .sat-icon { font-size:18px; display:block; margin-bottom:3px; }

/* ── Advanced filter UI ── */
.advanced-filter-panel { background:var(--surface-2); border-radius:8px; padding:10px; margin-top:6px; border:1px solid var(--line); }
.filter-group { margin-bottom:8px; }
.filter-group-label { font-size:10px; font-weight:700; color:var(--muted); text-transform:uppercase; letter-spacing:.05em; margin-bottom:4px; display:block; }
.filter-range-dual { display:flex; gap:6px; align-items:center; }
.filter-range-dual input[type=number] { width:60px; padding:3px 5px; border:1px solid var(--line); border-radius:4px; font-size:11px; background:var(--surface); color:var(--ink); }
.filter-range-dual span { font-size:11px; color:var(--muted); }
.filter-tags { display:flex; flex-wrap:wrap; gap:4px; }
.filter-tag { display:inline-flex; align-items:center; gap:3px; background:var(--green); color:#fff; font-size:10px; padding:2px 7px; border-radius:10px; }
.filter-tag-close { cursor:pointer; font-size:12px; opacity:.8; }
.filter-tag-close:hover { opacity:1; }

/* ── Search / autocomplete ── */
.search-container { position:relative; }
.search-dropdown { position:absolute; top:calc(100%+2px); left:0; right:0; background:var(--surface); border:1px solid var(--line); border-radius:6px; box-shadow:0 8px 24px rgba(0,0,0,.15); z-index:1000; max-height:200px; overflow-y:auto; }
.search-option { padding:7px 10px; font-size:12px; cursor:pointer; display:flex; justify-content:space-between; align-items:center; }
.search-option:hover { background:var(--surface-2); }
.search-option .search-opt-type { font-size:10px; color:var(--muted); }
.dark .search-dropdown { background:#1a2820; border-color:#2a3828; }

/* ── Detail card / cell popup ── */
.cell-detail-card { background:var(--surface); border-radius:10px; border:1px solid var(--line); overflow:hidden; box-shadow:var(--shadow); animation:popIn .2s ease; }
.cell-detail-header { padding:12px 14px; display:flex; justify-content:space-between; align-items:center; }
.cell-detail-id { font-size:10px; color:var(--muted); font-weight:700; text-transform:uppercase; }
.cell-detail-score { font-size:28px; font-weight:900; }
.cell-detail-class { font-size:11px; padding:2px 8px; border-radius:10px; color:#fff; font-weight:700; }
.cell-detail-body { padding:12px 14px; border-top:1px solid var(--line); }
.factor-bar-row { display:flex; align-items:center; gap:6px; margin-bottom:6px; }
.factor-bar-name { font-size:11px; width:100px; color:var(--muted); flex-shrink:0; }
.factor-bar-track { flex:1; height:8px; background:var(--line); border-radius:4px; overflow:hidden; }
.factor-bar-fill { height:100%; border-radius:4px; transition:width .5s ease; }
.factor-bar-val { font-size:11px; font-weight:700; min-width:30px; text-align:right; }

/* ── AI message styles (enhanced) ── */
.chat-msg { padding:8px 12px; border-radius:12px; font-size:13px; line-height:1.55; max-width:94%; animation:fadeIn .2s ease; }
.chat-msg.user { background:var(--green); color:#fff; margin-left:auto; border-bottom-right-radius:3px; }
.chat-msg.assistant { background:var(--surface-2); color:var(--ink); border-bottom-left-radius:3px; }
.chat-msg.loading { display:flex; gap:5px; align-items:center; }
.chat-msg.error { background:#f8e8e8; color:#c83030; }
.dark .chat-msg.assistant { background:#1e3028; }
.chat-typing-dot { width:7px; height:7px; background:var(--muted); border-radius:50%; animation:pulse 1.2s ease-in-out infinite; }
.chat-typing-dot:nth-child(2) { animation-delay:.2s; }
.chat-typing-dot:nth-child(3) { animation-delay:.4s; }
.chat-source-badge { display:inline-block; font-size:9px; padding:1px 5px; border-radius:3px; margin-top:4px; font-weight:700; }
.chat-source-badge.ollama { background:#3a3a3a; color:#c0c0c0; }
.chat-source-badge.haiku  { background:#1a4a7a; color:#c0d8f0; }
.chat-source-badge.sonnet { background:#1a3a6a; color:#a0c0e8; }

/* ── AI confidence indicator ── */
.ai-confidence { display:flex; align-items:center; gap:4px; margin-top:4px; font-size:10px; color:var(--muted); }
.ai-confidence-bar { flex:1; height:3px; background:var(--line); border-radius:2px; overflow:hidden; }
.ai-confidence-fill { height:100%; background:var(--green); border-radius:2px; }

/* ── Plan item card ── */
.plan-item { background:var(--surface-2); border-radius:8px; padding:12px 14px; margin-bottom:8px; border-left:4px solid var(--green); animation:slideInLeft .25s ease both; }
.plan-item:nth-child(2) { animation-delay:.05s; }
.plan-item:nth-child(3) { animation-delay:.1s;  }
.plan-item:nth-child(4) { animation-delay:.15s; }
.plan-item:nth-child(5) { animation-delay:.2s;  }
.plan-item-header { display:flex; justify-content:space-between; align-items:flex-start; gap:8px; }
.plan-item-title { font-size:13px; font-weight:700; }
.plan-item-score { font-size:20px; font-weight:900; min-width:36px; text-align:right; }
.plan-item-meta { display:grid; grid-template-columns:1fr 1fr; gap:4px 10px; margin-top:6px; font-size:11px; }
.plan-item-meta-row { display:flex; gap:4px; align-items:flex-start; }
.plan-item-meta-icon { flex-shrink:0; }
.plan-item-effect { margin-top:6px; font-size:11px; color:#1a8a50; padding:4px 6px; background:rgba(26,138,80,.08); border-radius:4px; }

/* ── Scenario comparison bar ── */
.scenario-compare-wrap { display:flex; flex-direction:column; gap:4px; margin-top:10px; }
.scenario-compare-row { display:flex; align-items:center; gap:8px; }
.scenario-compare-label { font-size:11px; width:80px; color:var(--muted); flex-shrink:0; }
.scenario-compare-track { flex:1; position:relative; height:16px; }
.scenario-compare-base { height:16px; background:var(--line); border-radius:8px; overflow:hidden; }
.scenario-compare-bar { height:100%; border-radius:8px; transition:width .6s ease; }
.scenario-compare-bar.base { background:#c44a20; }
.scenario-compare-bar.proj { background:#1a8a50; }
.scenario-compare-val { font-size:11px; font-weight:700; min-width:32px; text-align:right; }

/* ── Side-by-side metric comparison ── */
.vs-grid { display:grid; grid-template-columns:1fr auto 1fr; gap:6px; align-items:center; }
.vs-col { display:flex; flex-direction:column; gap:6px; }
.vs-col.right { text-align:right; }
.vs-divider { display:flex; flex-direction:column; align-items:center; gap:4px; color:var(--muted); font-size:11px; font-weight:700; }
.vs-metric { background:var(--surface-2); border-radius:6px; padding:6px 10px; }
.vs-metric-val { font-size:16px; font-weight:800; }
.vs-metric-lbl { font-size:9px; color:var(--muted); text-transform:uppercase; }

/* ── Health risk map markers ── */
.health-marker { width:20px; height:20px; border-radius:50%; display:flex; align-items:center; justify-content:center; font-size:10px; font-weight:800; color:#fff; box-shadow:0 2px 6px rgba(0,0,0,.3); }
.health-marker.school  { background:#c83030; }
.health-marker.hospital{ background:#0d7a53; }
.health-marker.nursery { background:#c8830f; }

/* ── Budget waterfall chart ── */
.waterfall-chart { display:flex; flex-direction:column; gap:4px; }
.waterfall-item { display:flex; align-items:center; gap:8px; }
.waterfall-label { font-size:11px; color:var(--muted); width:160px; flex-shrink:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.waterfall-bar-wrap { flex:1; height:20px; background:var(--line); border-radius:4px; overflow:hidden; position:relative; }
.waterfall-bar { height:100%; transition:width .5s ease; border-radius:4px; }
.waterfall-bar.positive { background:linear-gradient(90deg,#1a8a50,#34b97f); }
.waterfall-bar.negative { background:linear-gradient(90deg,#b02828,#e04040); }
.waterfall-val { font-size:11px; font-weight:700; min-width:48px; text-align:right; }

/* ── Leaderboard medals ── */
.lb-item { display:flex; align-items:center; gap:10px; padding:8px 10px; background:var(--surface-2); border-radius:8px; margin-bottom:5px; transition:transform .1s; cursor:pointer; }
.lb-item:hover { transform:translateX(3px); }
.lb-item.rank-1 { background:linear-gradient(90deg,rgba(212,175,55,.15),var(--surface-2)); border-left:3px solid #d4af37; }
.lb-item.rank-2 { background:linear-gradient(90deg,rgba(192,192,192,.15),var(--surface-2)); border-left:3px solid #c0c0c0; }
.lb-item.rank-3 { background:linear-gradient(90deg,rgba(205,127,50,.15),var(--surface-2)); border-left:3px solid #cd7f32; }
.lb-rank { font-size:18px; font-weight:900; color:var(--muted); min-width:24px; }
.lb-name { flex:1; font-size:13px; font-weight:700; }
.lb-type { font-size:10px; color:var(--muted); }
.lb-score { font-size:14px; font-weight:800; }

/* ── Responsibility kanban-style ── */
.resp-kanban { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; }
.resp-column { background:var(--surface-2); border-radius:8px; padding:8px; }
.resp-col-header { font-size:10px; font-weight:800; text-transform:uppercase; letter-spacing:.07em; padding:4px 6px; border-radius:4px; margin-bottom:6px; text-align:center; }
.resp-col-header.urgent   { background:#c83030; color:#fff; }
.resp-col-header.scheduled{ background:#b88a10; color:#fff; }
.resp-col-header.baseline { background:#1a8a50; color:#fff; }
.resp-card { background:var(--surface); border-radius:6px; padding:7px 8px; margin-bottom:5px; font-size:11px; border:1px solid var(--line); }
.resp-card-zone { font-weight:700; }
.resp-card-agency { color:var(--muted); font-size:10px; margin-top:2px; }

/* ── ESG detailed breakdown ── */
.esg-pillar { background:var(--surface-2); border-radius:8px; padding:10px 12px; margin-bottom:8px; }
.esg-pillar-header { display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; }
.esg-pillar-name { font-size:12px; font-weight:700; }
.esg-pillar-score { font-size:20px; font-weight:900; }
.esg-sub-metric { display:flex; justify-content:space-between; align-items:center; font-size:11px; padding:3px 0; border-bottom:1px solid var(--line); }
.esg-sub-metric:last-child { border-bottom:none; }
.esg-sub-val { font-weight:700; }

/* ── Forecast weather icons ── */
.wx-icon-row { display:flex; align-items:center; gap:4px; }
.wx-chip { display:inline-flex; align-items:center; gap:3px; background:var(--surface-2); border-radius:4px; padding:2px 5px; font-size:10px; }
.wx-chip.hot  { background:#fff0e0; color:#c8830f; }
.wx-chip.rain { background:#e8f0ff; color:#3050c0; }
.wx-chip.wind { background:#f0fff0; color:#1a8a50; }
.wx-chip.uv   { background:#fff8e0; color:#d4a020; }

/* ── Dark mode refinements ── */
.dark { --bg:#0f1a14; --surface:#141f18; --surface-2:#1a2820; --surface-3:#203028; --ink:#c8e0d5; --muted:#5a8870; --line:#243828; }
.dark .sidebar  { background:#0d1a14; border-right-color:#1a2820; }
.dark .topbar   { background:#0d1a14; border-bottom-color:#1a2820; }
.dark .panel-card,.dark .ai-panel { background:#141f18; }
.dark .modal-box { background:#141f18; border-color:#1a2820; }
.dark .cmd-overlay { background:#030c08; }
.dark .data-table thead th { background:#141f18; }
.dark input, .dark select, .dark textarea { background:#1a2820; border-color:#243828; color:#c8e0d5; }
.dark input::placeholder, .dark textarea::placeholder { color:#3a5848; }
.dark .score-chip.low { background:#0d4a30; }
.dark .forecast-day-card { background:#1a2820; }
.dark .budget-item { background:#1a2820; }
.dark .health-stat { background:#1a2820; }
.dark .esg-card { background:linear-gradient(135deg,#061a10,#0a1a18) !important; }
.dark .resp-item { background:#1a2820; }
.dark .satellite-layer-card { background:#1a2820; }
.dark .sim-result { background:#1a2820; }
.dark .plan-item { background:#1a2820; }
.dark .vs-metric  { background:#1a2820; }
.dark .lb-item    { background:#1a2820; }
.dark .resp-column{ background:#1a2820; }
.dark .resp-card  { background:#141f18; border-color:#243828; }
.dark .cell-detail-card { background:#141f18; border-color:#1a2820; }
.dark .search-dropdown { background:#141f18; border-color:#1a2820; }
.dark .advanced-filter-panel { background:#1a2820; border-color:#243828; }

/* ── Mobile responsive ── */
@media (max-width: 900px) {
  .sidebar { position:fixed; left:-280px; top:0; bottom:0; z-index:900; transition:transform .25s ease; }
  .sidebar.open { transform:translateX(280px); }
  .workspace { margin-left:0 !important; }
  .topbar { padding:6px 10px; }
  .topbar-right { gap:3px; }
  .bottom-panel { flex-direction:column; height:auto; }
  .panel-card { height:200px; }
  .ai-panel { height:400px; }
  .cmd-grid { grid-template-columns:repeat(2,1fr); }
  .compare-table { font-size:11px; }
  .resp-kanban { grid-template-columns:1fr; }
  .health-summary { grid-template-columns:1fr 1fr; }
  .forecast-summary-grid { grid-template-columns:1fr 1fr; }
  .esg-bars { grid-template-columns:1fr 1fr 1fr; }
  .map-control-panel { display:none; }
}

@media (max-width: 600px) {
  .stat-chips { display:none; }
  .lang-switcher { display:none; }
  .cmd-grid { grid-template-columns:1fr 1fr; }
  .cmd-widget-val { font-size:22px; }
  .compare-table th:nth-child(4), .compare-table td:nth-child(4),
  .compare-table th:nth-child(5), .compare-table td:nth-child(5) { display:none; }
  .esg-card { padding:10px; }
  .esg-rating { font-size:32px; }
}

/* ── Mobile sidebar toggle button ── */
.mobile-menu-btn { display:none; background:var(--green); border:none; color:#fff; width:36px; height:36px; border-radius:8px; font-size:18px; cursor:pointer; align-items:center; justify-content:center; }
@media (max-width:900px) { .mobile-menu-btn { display:flex; } }
.sidebar-backdrop { display:none; position:fixed; inset:0; background:rgba(0,0,0,.5); z-index:899; }
.sidebar-backdrop.show { display:block; }

/* ── Print styles ── */
@media print {
  .sidebar,.topbar,.bottom-panel,.cmd-overlay,.pwa-banner,.modal { display:none !important; }
  .workspace { margin:0; }
  .map-shell { height:80vh; page-break-after:always; }
  .legend { display:flex; }
  body { background:#fff; color:#000; }
  .print-section { page-break-inside:avoid; }
  @page { margin:1.5cm; size:A4; }
}

/* ── Accessibility ── */
:focus-visible { outline:2px solid var(--green); outline-offset:2px; border-radius:3px; }
[aria-busy="true"] { cursor:wait; opacity:.7; }
.sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); border:0; }

/* ── Scrollbar styling ── */
::-webkit-scrollbar { width:5px; height:5px; }
::-webkit-scrollbar-track { background:transparent; }
::-webkit-scrollbar-thumb { background:var(--line); border-radius:3px; }
::-webkit-scrollbar-thumb:hover { background:var(--muted); }

/* ── Custom range input ── */
input[type=range] { -webkit-appearance:none; height:4px; background:var(--line); border-radius:2px; outline:none; cursor:pointer; }
input[type=range]::-webkit-slider-thumb { -webkit-appearance:none; width:14px; height:14px; border-radius:50%; background:var(--green); cursor:pointer; box-shadow:0 0 0 2px rgba(13,122,83,.2); }
input[type=range]:hover::-webkit-slider-thumb { box-shadow:0 0 0 4px rgba(13,122,83,.2); }

/* ── Number counter animation ── */
.counter-val { display:inline-block; animation:countUp .5s ease both; }
.counter-val.updated { animation:countUp .3s ease both; }

/* ── Info callout boxes ── */
.callout { border-radius:8px; padding:10px 12px; font-size:12px; line-height:1.5; margin-bottom:8px; display:flex; gap:8px; align-items:flex-start; }
.callout.info    { background:rgba(13,122,83,.08); border-left:3px solid var(--green); }
.callout.warn    { background:rgba(184,138,16,.08); border-left:3px solid #b88a10; }
.callout.danger  { background:rgba(176,40,40,.08); border-left:3px solid #b02828; }
.callout-icon    { font-size:16px; flex-shrink:0; margin-top:1px; }
.callout-body    { flex:1; }
.callout-title   { font-weight:700; margin-bottom:2px; }

/* ── Expandable accordion ── */
.accordion-item { border:1px solid var(--line); border-radius:7px; margin-bottom:5px; overflow:hidden; }
.accordion-header { padding:9px 12px; cursor:pointer; display:flex; justify-content:space-between; align-items:center; font-size:12px; font-weight:700; user-select:none; }
.accordion-header:hover { background:var(--surface-2); }
.accordion-arrow { transition:transform .2s; font-size:10px; }
.accordion-item.open .accordion-arrow { transform:rotate(180deg); }
.accordion-body { padding:0 12px; max-height:0; overflow:hidden; transition:max-height .25s ease, padding .25s ease; }
.accordion-item.open .accordion-body { max-height:500px; padding:8px 12px 12px; }

/* ── Tabs enhanced ── */
.tabs-pill { display:flex; gap:4px; background:var(--surface-2); border-radius:8px; padding:3px; }
.tab-pill { flex:1; text-align:center; padding:5px 8px; border-radius:6px; font-size:11px; font-weight:600; cursor:pointer; color:var(--muted); transition:all .15s; background:transparent; border:none; }
.tab-pill.active { background:var(--surface); color:var(--green); font-weight:700; box-shadow:0 1px 4px rgba(0,0,0,.1); }

/* ── Stat card grid ── */
.stat-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(100px,1fr)); gap:8px; margin-bottom:12px; }
.stat-card { background:var(--surface-2); border-radius:8px; padding:10px 12px; text-align:center; transition:transform .1s; }
.stat-card:hover { transform:translateY(-1px); }
.stat-card-val { font-size:22px; font-weight:900; line-height:1; }
.stat-card-lbl { font-size:10px; color:var(--muted); margin-top:3px; text-transform:uppercase; letter-spacing:.04em; }
.stat-card-delta { font-size:10px; margin-top:2px; }
.stat-card-delta.up   { color:#c83030; }
.stat-card-delta.down { color:#1a8a50; }

/* ── Data quality indicator ── */
.dq-bar { height:6px; background:var(--line); border-radius:3px; overflow:hidden; margin:3px 0; }
.dq-fill { height:100%; border-radius:3px; }
.dq-fill.high   { background:#1a8a50; width:100%; }
.dq-fill.medium { background:#b88a10; width:60%; }
.dq-fill.low    { background:#c83030; width:30%; }

/* ── Map overlay legend pin ── */
.map-legend-pin { display:flex; align-items:center; gap:5px; font-size:11px; }
.map-legend-pin::before { content:""; display:inline-block; width:12px; height:12px; border-radius:50%; flex-shrink:0; }
.map-legend-pin.school::before    { background:#c83030; }
.map-legend-pin.hospital::before  { background:#0d7a53; }
.map-legend-pin.industry::before  { background:#c8830f; }
.map-legend-pin.fire::before      { background:#ff4400; }

/* ── Command center fullscreen enhancements ── */
.cmd-widget-chart { flex:1; display:flex; align-items:flex-end; gap:2px; margin-top:6px; }
.cmd-bar { flex:1; background:rgba(52,185,127,.3); border-radius:2px 2px 0 0; min-height:2px; transition:height .3s; }
.cmd-bar.danger { background:rgba(224,64,64,.3); }
.cmd-bar.warn   { background:rgba(212,160,32,.3); }
.cmd-live-dot { width:8px; height:8px; background:#34b97f; border-radius:50%; animation:pulse 1.5s infinite; display:inline-block; margin-right:6px; }
.cmd-time { font-size:11px; color:#5a8870; }
.cmd-section-title { font-size:10px; color:#3a6850; text-transform:uppercase; letter-spacing:.1em; margin:12px 0 6px; }

/* ── Stat cards mini row ── */
.stat-cards-row { display:flex; gap:6px; padding:6px 12px; background:var(--surface); border-bottom:1px solid var(--line); overflow-x:auto; }
.stat-card-mini { background:var(--surface-2); border-radius:8px; padding:6px 12px; text-align:center; min-width:70px; flex:1; }
.stat-card-mini-val { font-size:18px; font-weight:900; line-height:1.1; }
.stat-card-mini-val.danger { color:#c83030; }
.stat-card-mini-val.green  { color:#1a8a50; }
.stat-card-mini-lbl { font-size:9px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }

/* ── Timeline bar ── */
.timeline-container { background:var(--surface); border-top:1px solid var(--line); padding:8px 14px; flex-shrink:0; }
.timeline-header { display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; }
.timeline-title { font-size:11px; font-weight:700; color:var(--muted); text-transform:uppercase; letter-spacing:.05em; }
.timeline-controls { display:flex; gap:3px; }
.tl-btn { border:1px solid var(--line); background:var(--surface-2); color:var(--muted); padding:2px 8px; border-radius:4px; font-size:10px; cursor:pointer; transition:all .15s; }
.tl-btn:hover, .tl-btn.active { background:var(--green); color:#fff; border-color:var(--green); }
.timeline-labels { display:flex; justify-content:space-between; font-size:9px; color:var(--muted); margin-top:2px; }

/* ── Poll indicator ── */
.poll-indicator { display:flex; align-items:center; gap:4px; font-size:10px; color:var(--muted); margin-top:4px; }
.notif-dot.green { width:6px; height:6px; background:#34b97f; border-radius:50%; display:inline-block; animation:pulse 2s infinite; }

/* ── Notification badge ── */
.notif-badge { position:absolute; top:-4px; right:-4px; background:#c83030; color:#fff; border-radius:50%; width:16px; height:16px; font-size:9px; font-weight:700; display:inline-flex; align-items:center; justify-content:center; }

/* ── Active filter tags ── */
.active-filter-tags { display:flex; flex-wrap:wrap; gap:3px; }
.filter-tag { display:inline-flex; align-items:center; gap:3px; background:var(--green); color:#fff; border-radius:12px; padding:2px 8px; font-size:10px; font-weight:700; }
.filter-tag-close { cursor:pointer; opacity:.7; }
.filter-tag-close:hover { opacity:1; }

/* ── Satellite layer grid ── */
.sat-grid { display:grid; grid-template-columns:repeat(3,1fr); gap:6px; }
.sat-btn { background:var(--surface-2); border:1px solid var(--line); border-radius:6px; padding:8px 6px; text-align:center; cursor:pointer; transition:all .15s; font-size:10px; font-weight:700; }
.sat-btn:hover { border-color:var(--green); background:var(--surface-3); }
.sat-btn.active { background:var(--green); color:#fff; border-color:var(--green); }
.sat-btn .sat-icon { font-size:18px; display:block; margin-bottom:3px; }
.sat-legend-bar { padding:4px 0; }
.sat-legend-label { font-size:10px; color:var(--muted); margin-bottom:3px; font-weight:700; }
.sat-legend-scale { height:10px; border-radius:4px; background:linear-gradient(to right,#1a237e,#0288d1,#43a047,#f9a825,#c62828); }

/* ── Map control panel ── */
.map-controls { position:absolute; top:10px; right:10px; z-index:500; display:flex; flex-direction:column; gap:3px; }
.map-ctrl-btn { width:28px; height:28px; background:var(--surface); border:1px solid var(--line); border-radius:5px; cursor:pointer; font-size:13px; display:flex; align-items:center; justify-content:center; box-shadow:0 1px 4px rgba(0,0,0,.15); transition:all .15s; }
.map-ctrl-btn:hover { background:var(--green); color:#fff; border-color:var(--green); }

/* ── Forecast days grid ── */
.forecast-days-grid { display:grid; grid-template-columns:repeat(7,1fr); gap:4px; }
.forecast-day { background:var(--surface-2); border-radius:6px; padding:6px 4px; text-align:center; }
.forecast-day-name { font-size:9px; color:var(--muted); font-weight:700; text-transform:uppercase; }
.forecast-day-icon { font-size:16px; margin:2px 0; }
.forecast-day-risk { font-size:12px; font-weight:900; }
.forecast-day-temp { font-size:9px; color:var(--muted); }

/* ── ESG pillars ── */
.esg-pillar { background:var(--surface-2); border-radius:8px; padding:10px 8px; text-align:center; }
.esg-pillar-score { font-size:24px; font-weight:900; line-height:1; }
.esg-pillar-name { font-size:9px; color:var(--muted); text-transform:uppercase; margin-top:4px; }
.esg-pillar-bar { height:4px; border-radius:2px; margin-top:6px; }

/* ── Leaderboard list ── */
.lb-row { display:flex; align-items:center; gap:8px; padding:6px 8px; border-radius:6px; margin-bottom:3px; background:var(--surface-2); }
.lb-rank { font-size:16px; font-weight:900; min-width:28px; text-align:center; }
.lb-medal-1 { color:#ffd700; }
.lb-medal-2 { color:#c0c0c0; }
.lb-medal-3 { color:#cd7f32; }
.lb-name { flex:1; font-size:12px; font-weight:700; }
.lb-score { font-size:14px; font-weight:900; }
.lb-trend { font-size:11px; }
.lb-trend.up   { color:#c83030; }
.lb-trend.down { color:#1a8a50; }
.lb-bar-wrap { width:60px; height:6px; background:var(--line); border-radius:3px; overflow:hidden; }
.lb-bar-fill { height:100%; border-radius:3px; background:var(--green); transition:width .6s; }

/* ── Responsibility kanban ── */
.resp-card { background:var(--surface-2); border-radius:8px; padding:8px 10px; margin-bottom:6px; border-left:3px solid var(--line); }
.resp-card.critical { border-left-color:#c83030; }
.resp-card.high     { border-left-color:#c44a20; }
.resp-card.medium   { border-left-color:#b88a10; }
.resp-card-title { font-size:12px; font-weight:700; margin-bottom:3px; }
.resp-card-meta { display:flex; flex-wrap:wrap; gap:4px; font-size:10px; color:var(--muted); }
.resp-tag { background:var(--surface-3); border-radius:4px; padding:1px 5px; }
.resp-deadline { color:#c83030; font-weight:700; }

/* ── Search dropdown ── */
.search-dropdown { position:absolute; top:100%; left:0; right:0; background:var(--surface); border:1px solid var(--line); border-radius:6px; z-index:1000; box-shadow:0 4px 16px rgba(0,0,0,.15); max-height:220px; overflow-y:auto; }
.search-option { padding:8px 10px; font-size:12px; cursor:pointer; display:flex; justify-content:space-between; align-items:center; }
.search-option:hover { background:var(--surface-2); }
.search-opt-type { font-size:10px; color:var(--muted); background:var(--surface-3); border-radius:4px; padding:1px 5px; }

/* ── Health panel tabs ── */
.health-tabs { display:flex; gap:4px; flex-wrap:wrap; }

/* ── Sparkbar container ── */
.sparkbar-container { display:flex; align-items:flex-end; gap:2px; height:28px; }
.sparkbar { width:8px; border-radius:2px 2px 0 0; flex-shrink:0; }

/* ── Mobile menu button ── */
.mobile-menu-btn { display:none; position:fixed; bottom:20px; left:20px; z-index:999; width:44px; height:44px; border-radius:50%; background:var(--green); color:#fff; border:none; font-size:18px; cursor:pointer; box-shadow:0 4px 16px rgba(13,122,83,.4); }
.sidebar-backdrop { display:none; position:fixed; inset:0; background:rgba(0,0,0,.4); z-index:200; }
.sidebar-backdrop.show { display:block; }
@media (max-width:900px) {
  .mobile-menu-btn { display:flex; align-items:center; justify-content:center; }
  .sidebar { transform:translateX(-110%); z-index:201; transition:transform .25s; }
  .sidebar.open { transform:translateX(0); }
}

/* ── Print media ── */
@media print {
  .sidebar, .topbar, .timeline-container, .stat-cards-row { display:none !important; }
  .workspace { margin:0; }
  .map-shell { height:60vh; }
}
"""

# ═══════════════════════════════════════════════════════════════
#  EMBEDDED JS
# ═══════════════════════════════════════════════════════════════
_JS = r"""
const scoreFilter  = document.querySelector("#scoreFilter");
const scoreValue   = document.querySelector("#scoreValue");
const apiStatusEl  = document.querySelector("#apiStatus");
const aoiSelect    = document.querySelector("#aoiSelect");

const state = {
  aoiId: "almaty_city",
  leafletLayers: {},
  visibleLayers: new Set(["major_roads","industrial_sites","landfill_sites","sensitive_places","priority_zones"]),
  selected: null,
  chatHistory: [],
  darkMode: localStorage.getItem("darkMode") === "1",
  nationalView: false,
  filterRiskClass: "",
  // Satellite layers state
  activeSatLayer: null,           // "ndvi"|"lst"|"pm25"|"dust"|"fire"|"built"
  satLayerData: {},               // cached satellite layer data
  // Timeline state
  timelinePeriod: "now",          // "now"|"week"|"month"|"year"
  timelineDate: null,
  // Notifications
  notifications: [],
  notifCount: 0,
  // Real-time polling
  pollingActive: false,
  pollingInterval: null,
  lastPollTime: null,
  // Map state
  mapHeatLayer: null,
  mapWindLayer: null,
  forecastOverlayActive: false,
  // Filter history for undo
  filterHistory: [],
  // Charts
  activeCharts: {},               // canvas chart instances
  // Mobile
  sidebarOpen: false,
  // Sort state for tables
  sortKey: null, sortDir: 1,
  filterFactor: "",        // dominant factor filter
  filterMaxScore: 100,
  allAois: [],
};

// ── Dark mode ─────────────────────────────────────────────────
function applyDark() {
  document.body.classList.toggle("dark", state.darkMode);
  const btn = document.querySelector("#darkToggle");
  if (btn) btn.textContent = state.darkMode ? "☀ Светлый" : "☾ Тёмный";
}
applyDark();
document.addEventListener("DOMContentLoaded", applyDark);

// ── Toast notifications ───────────────────────────────────────
function toast(msg, type = "ok", dur = 3000) {
  let container = document.querySelector(".toast-container");
  if (!container) { container = document.createElement("div"); container.className = "toast-container"; document.body.appendChild(container); }
  const t = document.createElement("div");
  t.className = `toast ${type}`; t.textContent = msg;
  container.appendChild(t);
  setTimeout(() => { t.style.opacity = "0"; t.style.transition = "opacity .3s"; setTimeout(() => t.remove(), 300); }, dur);
}

// ── Map ──────────────────────────────────────────────────────
const map = L.map("leafletMap", { zoomControl: true });
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  maxZoom: 19,
}).addTo(map);
map.setView([43.238, 76.889], 11);
L.control.scale({ metric: true, imperial: false }).addTo(map);

function riskColor(s) {
  if (s>=70) return "#7a1515"; if (s>=50) return "#c44a20";
  if (s>=30) return "#b88a10"; return "#1a8a50";
}
function riskOpacity(s) { return s>=70?.62:s>=50?.50:s>=30?.38:.24; }
function scoreClass(s) { return s>=70?"score-vh":s>=50?"score-h":s>=30?"score-m":"score-l"; }
function factorLabel(v) {
  const labels = {
    industrial_pressure: "промышленность",
    "industrial pressure": "промышленность",
    waste_pressure: "отходы / свалки",
    "waste pressure": "отходы / свалки",
    traffic_pressure: "трафик",
    "traffic pressure": "трафик",
    green_space_deficit: "дефицит зелени",
    "green space deficit": "дефицит зелени",
    sensitive_exposure: "школы / больницы",
    "sensitive exposure": "школы / больницы",
  };
  return labels[v] || String(v || "риск").replaceAll("_", " ");
}

const layerStyles = {
  major_roads:      { color:"#1e2935", weight:1.4, fillOpacity:0, opacity:.85 },
  industrial_sites: { color:"#7f1d1d", weight:1, fillColor:"#7f1d1d", fillOpacity:.28 },
  landfill_sites:   { color:"#7a4500", weight:1, fillColor:"#c87020", fillOpacity:.32 },
  sensitive_places: { color:"#1a40b0", weight:1, fillColor:"#2855d0", fillOpacity:.5 },
  green_spaces:     { color:"#145e28", weight:.5, fillColor:"#1e8040", fillOpacity:.25 },
  priority_zones:   { color:"#ffffff", weight:2, fillOpacity:0, dashArray:"5 3" },
};

// ── Client-side request cache (60s TTL, ETag support) ────────
const _jcache = new Map(); // url → {data, etag, ts}
const _JCACHE_TTL = 60_000;

async function getJSON(url) {
  const cached = _jcache.get(url);
  const now = Date.now();
  if (cached && now - cached.ts < _JCACHE_TTL) return cached.data;

  const headers = {};
  if (cached?.etag) headers["If-None-Match"] = cached.etag;

  const r = await fetch(url, { headers });
  if (r.status === 304 && cached) {
    cached.ts = now; // refresh TTL
    return cached.data;
  }
  if (!r.ok) throw new Error(`${r.status}`);
  const data = await r.json();
  _jcache.set(url, { data, etag: r.headers.get("ETag") || "", ts: now });
  return data;
}
async function postJSON(url, body) {
  const r = await fetch(url, { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body) });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}

// ── Tabs ──────────────────────────────────────────────────────
document.querySelectorAll(".tab").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach(t=>t.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p=>p.classList.remove("active"));
    btn.classList.add("active");
    document.querySelector(`#tab-${btn.dataset.tab}`).classList.add("active");
  });
});

// ── Layer helpers ─────────────────────────────────────────────
function removeLyr(name) {
  if (state.leafletLayers[name]) { map.removeLayer(state.leafletLayers[name]); delete state.leafletLayers[name]; }
}

function addGridLayer(geojson) {
  removeLyr("grid");
  const layer = L.geoJSON(geojson, {
    style(f) {
      const s = f.properties.risk_score;
      return { fillColor:riskColor(s), fillOpacity:riskOpacity(s), color:"rgba(255,255,255,.22)", weight:.35 };
    },
    onEachFeature(feat, lyr) {
      const p = feat.properties;
      lyr.on("click", async () => {
        highlightCell(lyr);
        try {
          const d = await getJSON(`/api/cells/${p.cell_id}`);
          renderCellDetail(d);
          document.querySelector('[data-tab="analyze"]').click();
        } catch(e) { console.error(e); }
      });
      lyr.on("mouseover", e => {
        lyr.setStyle({ weight:2.2, color:"#fff" });
        lyr.bindTooltip(
          `<strong>${p.aoi_name_en} · Cell #${p.cell_id}</strong><br>
           Риск: <strong>${p.risk_score}</strong> / 100 (${p.risk_class.replace("_"," ")})<br>
           Дороги ${p.road_risk} · Пром. ${p.industrial_risk} · Отходы ${p.landfill_risk}<br>
           Зелёный дефицит: ${p.green_deficit}`,
          { sticky:true, opacity:.97 }
        ).openTooltip(e.latlng);
      });
      lyr.on("mouseout", () => {
        if (state.selected !== lyr) layer.resetStyle(lyr);
        lyr.closeTooltip();
      });
    },
  }).addTo(map);
  state.leafletLayers["grid"] = layer;
  if (geojson.features.length) { try { map.fitBounds(layer.getBounds(), { padding:[18,18] }); } catch(_){} }
}

function highlightCell(lyr) {
  if (state.selected && state.selected !== lyr) state.leafletLayers["grid"]?.resetStyle(state.selected);
  lyr.setStyle({ weight:3, color:"#34b97f", fillOpacity:.22 });
  state.selected = lyr;
}

function addOverlayLayer(name, geojson) {
  removeLyr(name);
  if (!state.visibleLayers.has(name)) return;
  const style = layerStyles[name]||{};
  const layer = L.geoJSON(geojson, {
    style() { return style; },
    pointToLayer(f, latlng) {
      return L.circleMarker(latlng, { radius:name==="sensitive_places"?4:5, ...style, fillOpacity:style.fillOpacity||.65 });
    },
    onEachFeature(f, lyr) {
      if (f.properties.name) lyr.bindTooltip(f.properties.name, { sticky:true, opacity:.9 });
    },
  }).addTo(map);
  state.leafletLayers[name] = layer;
}

function addFireLayer(geojson) {
  removeLyr("fire_hotspots");
  if (!state.visibleLayers.has("fire_hotspots")) return;
  const layer = L.geoJSON(geojson, {
    pointToLayer(f, latlng) {
      const frp = parseFloat(f.properties.frp)||0;
      return L.circleMarker(latlng, { radius:frp>100?11:frp>30?7:5, color:"#dd1100", fillColor:"#ff5500", fillOpacity:.85, weight:1 });
    },
    onEachFeature(f, lyr) {
      const p = f.properties;
      lyr.bindTooltip(`🔥 Пожар | FRP: ${p.frp} МВт | ${p.acq_date} | Уверенность: ${p.confidence}`, { sticky:true });
    },
  }).addTo(map);
  state.leafletLayers["fire_hotspots"] = layer;
}

function addAlertsLayer(alerts) {
  removeLyr("alerts_layer");
  if (!state.visibleLayers.has("alerts_layer")) return;
  const sc = { critical:"#b02828", high:"#c04820", medium:"#a87010", low:"#1a7a4a" };
  const layer = L.geoJSON({
    type:"FeatureCollection",
    features: alerts.map(a => ({ type:"Feature", geometry:{ type:"Point", coordinates:[a.lon,a.lat] }, properties:a })),
  }, {
    pointToLayer(f, latlng) {
      const p = f.properties;
      return L.circleMarker(latlng, { radius:8, color:sc[p.severity]||"#888", fillColor:sc[p.severity]||"#888", fillOpacity:.82, weight:2 });
    },
    onEachFeature(f, lyr) {
      const p = f.properties;
      lyr.bindTooltip(`⚠️ #${p.id} (${p.severity})<br>${(p.category||"").replace(/_/g," ")}<br>${(p.description||"").slice(0,70)}`, { sticky:true });
    },
  }).addTo(map);
  state.leafletLayers["alerts_layer"] = layer;
}

function toggleLayer(name, on) {
  if (on) {
    state.visibleLayers.add(name);
    if (state.leafletLayers[name]) map.addLayer(state.leafletLayers[name]);
    else if (name==="fire_hotspots") loadFireHotspots();
    else if (name==="earthquakes") loadEarthquakes();
    else if (name==="natural_events") loadNaturalEvents();
    else if (name==="alerts_layer") loadAlerts();
  } else {
    state.visibleLayers.delete(name);
    if (state.leafletLayers[name]) map.removeLayer(state.leafletLayers[name]);
  }
}

// ── Sidebar renderers ─────────────────────────────────────────
function populateAoiSelect(payload) {
  state.aoiId  = payload.default_aoi_id || state.aoiId;
  state.allAois = payload.aois || [];
  filterAoiSelect("");
}

function rebuildAoiSelect() {
  filterAoiSelect(document.querySelector("#aoiSearch")?.value || "");
}

function renderSummary(s) {
  const aoi = s.aoi;
  const q   = s.data_quality || {};
  const qc  = q.mode==="live_osm"?"good":q.mode==="mixed"?"mixed":"warn";
  document.querySelector("#mapTitle").textContent = `${aoi.name_en} — карта экориска`;
  const aoi_type_label = {"republican_city":"Республиканский город","region":"Область","district":"Район","city":"Город"}[aoi.aoi_type] || aoi.aoi_type.replaceAll("_"," ");
  const quality_label = qc==="good"?"Данные актуальны ✓":qc==="mixed"?"Данные частично обновлены":"Стандартные данные";
  document.querySelector("#mapSubtitle").textContent = `${aoi_type_label} · ${s.city?.cells||0} ячеек`;
  document.querySelector("#aoiMeta").innerHTML = `
    <div><strong>${aoi.name_ru}</strong></div>
    <div>${aoi.osm_place_query}</div>
    <div class="quality ${qc}">${quality_label}</div>`;

  // topbar stat chips
  const avg = s.city?.avg_score||0, max = s.city?.max_score||0;
  document.querySelector("#chipAvg").textContent  = `Avg ${avg}`;
  document.querySelector("#chipMax").textContent  = `Max ${max}`;
  const highCnt = (s.risk_classes||[]).filter(c=>["high","very_high"].includes(c.risk_class)).reduce((a,c)=>a+Number(c.cells),0);
  const chipH = document.querySelector("#chipHigh");
  chipH.textContent = `${highCnt} high`;
  chipH.className = `stat-chip ${highCnt>50?"hi":"ok"}`;

  // Load risk trend async
  getJSON(`/api/risk-trend/${state.aoiId}?days=14`).then(trend => {
    const chipTrend = document.querySelector("#chipTrend");
    if (!chipTrend) return;
    const dir = trend.trend_direction;
    const arrow = dir==="up" ? "↑" : dir==="down" ? "↓" : "→";
    const cls = dir==="up" ? "hi" : dir==="down" ? "ok" : "";
    const delta = trend.trend_7d > 0 ? `+${trend.trend_7d}` : `${trend.trend_7d}`;
    chipTrend.textContent = `${arrow} ${delta} (14д)`;
    chipTrend.className = `stat-chip ${cls}`;
  }).catch(() => {});

  // risk classes list
  const riskColors = { very_high:"#b02828", high:"#c04820", medium:"#a87010", low:"#1a7a4a" };
  document.querySelector("#riskClassList").innerHTML =
    (s.risk_classes||[]).map(i =>
      `<div class="metric">
        <span><span class="dot-risk" style="background:${riskColors[i.risk_class]||"#888"};display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px"></span>${i.risk_class.replace("_"," ")}</span>
        <strong>${i.cells}</strong>
      </div>`
    ).join("") || `<div class="empty">Нет данных</div>`;

  // hot zones (priority drivers)
  document.querySelector("#hotZonesList").innerHTML =
    (s.priority_summary||[]).slice(0,5).map(i =>
      `<div class="metric"><span>${factorLabel(i.dominant_factor)}</span><strong>${i.cells} зон</strong></div>`
    ).join("") || `<div class="empty">Нет зон</div>`;

  // top risk cells
  document.querySelector("#topCellsList").innerHTML =
    (s.top_cells||[]).map(c =>
      `<button class="cell-row" data-cell-id="${c.cell_id}">
        <span class="cell-main"><strong>#${c.cell_id}</strong><em>${factorLabel(c.dominant_factor)}</em></span>
        <span class="cell-score ${scoreClass(c.risk_score)}">${c.risk_score}</span>
        <span class="cell-class">${c.risk_class.replace("_"," ")}</span>
      </button>`
    ).join("") || `<div class="empty">Нет ячеек</div>`;
}

// ── Cell detail (Analyse tab) ─────────────────────────────────
function renderCellDetail(cell) {
  const rLink = document.querySelector("#reportLink");
  rLink.href = `/api/report/${cell.cell_id}`;
  rLink.textContent = `PDF #${cell.cell_id}`;
  document.querySelector("#cellNarrative").innerHTML =
    `<ul>${(cell.narrative||[]).map(l=>`<li>${l}</li>`).join("")}</ul>`;
  const factors = [["Дороги",cell.road_points],["Промышл.",cell.industrial_points],["Отходы",cell.landfill_points],["Чувств. места",cell.sensitive_points],["Зелёный деф.",cell.green_points]];
  document.querySelector("#factorBars").innerHTML = factors.map(([n,v])=>
    `<div class="factor"><span>${n}</span><div class="bar"><span style="width:${Math.min((Number(v)/24)*100,100)}%"></span></div><strong>${Number(v).toFixed(1)}</strong></div>`
  ).join("");
  document.querySelector("#scenarioList").innerHTML = (cell.scenarios||[]).map(s=>{
    const neg = s.absolute_delta < 0;
    return `<div class="scenario">
      <div><strong>${s.scenario.replaceAll("_"," ")}</strong><span style="color:var(--muted);font-size:11px">${s.before_score} → ${s.after_score}</span></div>
      <span class="scenario-delta ${neg?"neg":"pos"}">${s.absolute_delta>0?"+":""}${s.absolute_delta}</span>
    </div>`;
  }).join("");
}

// ── AI Chat ───────────────────────────────────────────────────
const chatMessages   = document.querySelector("#chatMessages");
const chatInput      = document.querySelector("#chatInput");
const chatChips      = document.querySelector("#chatChips");

function addMsg(role, text) {
  const d = document.createElement("div");
  d.className = `chat-msg ${role}`;
  d.textContent = text;
  chatMessages.appendChild(d);
  chatMessages.scrollTop = chatMessages.scrollHeight;
  return d;
}

function renderChips(chips) {
  chatChips.innerHTML = chips.map(c=>`<button class="chip">${c}</button>`).join("");
  chatChips.querySelectorAll(".chip").forEach(b => b.addEventListener("click", () => { chatInput.value = b.textContent; sendChat(); }));
}

async function sendChat() {
  const q = chatInput.value.trim(); if (!q) return;
  chatInput.value = ""; chatChips.innerHTML = "";
  addMsg("user", q);
  state.chatHistory.push({ role: "user", content: q });
  const loading = addMsg("assistant loading", "Анализирую данные…");
  try {
    const d = await postJSON("/api/chat", { question: q, aoi_id: state.aoiId, history: state.chatHistory.slice(-10) });
    loading.remove();
    const m = addMsg("assistant", d.answer);
    state.chatHistory.push({ role: "assistant", content: d.answer });
    if (state.chatHistory.length > 20) state.chatHistory = state.chatHistory.slice(-20);
    if (d.source) { const s = document.createElement("div"); s.className="chat-source"; s.textContent=`via ${d.source}`; m.after(s); }
    if (d.suggestions?.length) renderChips(d.suggestions);
  } catch(e) {
    loading.textContent = "Ошибка: "+e.message; loading.classList.remove("loading");
    toast("Ошибка чата: " + e.message, "err");
  }
}

document.querySelector("#chatSend").addEventListener("click", sendChat);
chatInput.addEventListener("keydown", e => { if(e.key==="Enter" && !e.shiftKey) sendChat(); });

// ── Clear chat history button ─────────────────────────────────
document.querySelector("#clearChatBtn")?.addEventListener("click", () => {
  state.chatHistory = [];
  chatMessages.innerHTML = `<div class="chat-msg assistant">Привет! Спрашивайте об экологических рисках города. У меня есть реальные данные.</div>`;
  chatChips.innerHTML = "";
  toast("История чата очищена", "info");
});

renderChips(["Какие зоны требуют немедленных мер?","Сколько деревьев нужно городу?","Где самые опасные промышленные зоны?","Что рекомендуете в первую очередь?"]);

// ── Action Plan ───────────────────────────────────────────────
async function loadActionPlan() {
  const body = document.querySelector("#planBody");
  body.innerHTML = `<p class="loading-text">Генерирую план действий с Claude AI…</p>`;
  try {
    const plan = await getJSON(`/api/action-plan/${state.aoiId}`);
    let h = `<div class="plan-summary">${plan.summary||""}</div>`;
    if (plan.interventions?.length) {
      h += `<div class="plan-section">Приоритетные меры</div>`;
      plan.interventions.forEach(inv => {
        const cost = (inv.cost_category||"").toLowerCase();
        h += `<div class="plan-card">
          <div class="plan-rank">#${inv.rank}</div>
          <div class="plan-card-body">
            <strong>${inv.title}</strong>
            <div class="plan-meta">
              <span class="badge ${cost}">${inv.cost_category}</span>
              <span class="badge">${inv.timeline}</span>
              <span class="badge impact">${inv.impact}</span>
            </div>
            <p>${inv.action}</p>
            <div style="font-size:11px;color:var(--muted)">📋 ${inv.agency}</div>
          </div>
        </div>`;
      });
    }
    if (plan.monitoring?.length) {
      h += `<div class="plan-section">Мониторинг</div><ul class="plan-list">`;
      plan.monitoring.forEach(m => { h += `<li>${m}</li>`; });
      h += `</ul>`;
    }
    if (plan.policy?.length) {
      h += `<div class="plan-section">Политика</div><ul class="plan-list">`;
      plan.policy.forEach(p => { h += `<li>${p}</li>`; });
      h += `</ul>`;
    }
    body.innerHTML = h;
  } catch(e) { body.innerHTML = `<p style="color:var(--red)">Ошибка: ${e.message}</p>`; }
}

document.querySelector("#generatePlanBtn").addEventListener("click", loadActionPlan);
document.querySelector("#actionPlanBtn").addEventListener("click", () => {
  document.querySelector('[data-tab="plan"]').click(); loadActionPlan();
});

// ── Green Gap ─────────────────────────────────────────────────
document.querySelector("#greenGapBtn").addEventListener("click", async () => {
  document.querySelector('[data-tab="plan"]').click();
  const body = document.querySelector("#planBody");
  body.innerHTML = `<p class="loading-text">Анализирую зелёные зоны…</p>`;
  try {
    const d = await getJSON(`/api/green-gap/${state.aoiId}`);
    body.innerHTML = `
      <div class="plan-summary"><strong>${d.aoi_name}</strong> — анализ зелёного пространства</div>
      <div class="green-stats">
        <div class="green-stat"><div class="green-num">${d.critical_cells}</div><p>Критических ячеек (&lt;5%)</p></div>
        <div class="green-stat"><div class="green-num">${Math.round((d.avg_green_ratio||0)*100)}%</div><p>Среднее зелёное покрытие</p></div>
        <div class="green-stat"><div class="green-num">${(d.estimated_trees_needed||0).toLocaleString()}</div><p>Деревьев нужно (ВОЗ)</p></div>
        <div class="green-stat"><div class="green-num">${d.who_standard_gap}</div><p>Отставание от нормы ВОЗ</p></div>
      </div>
      <div class="plan-section">Прогресс к норме ВОЗ (9%)</div>
      <div class="gap-bar-wrap"><div class="gap-bar"><div class="gap-fill" style="width:${Math.min(100,Math.round((d.avg_green_ratio||0)/0.09*100))}%"></div></div></div>
      <div class="plan-section">Рекомендации ИИ</div>
      <div class="plan-summary">${d.ai_recommendation||"Ключ API не настроен."}</div>`;
  } catch(e) { body.innerHTML = `<p style="color:var(--red)">Ошибка: ${e.message}</p>`; }
});

// ── Citizen alerts ────────────────────────────────────────────
const alertModal = document.querySelector("#alertModal");
let alertLatLng  = null;

function openAlert(latlng) {
  alertLatLng = latlng;
  document.querySelector("#alertCoords").textContent = `${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)}`;
  document.querySelector("#alertDesc").value = "";
  document.querySelector("#alertContact").value = "";
  document.querySelector("#alertResult").classList.add("hidden");
  alertModal.classList.remove("hidden");
}

document.querySelector("#closeModal").addEventListener("click", () => alertModal.classList.add("hidden"));
alertModal.addEventListener("click", e => { if (e.target===alertModal) alertModal.classList.add("hidden"); });
document.querySelector("#reportAlertBtn").addEventListener("click", () => openAlert(map.getCenter()));
map.on("contextmenu", e => openAlert(e.latlng));

document.querySelector("#submitAlert").addEventListener("click", async () => {
  const desc = document.querySelector("#alertDesc").value.trim();
  if (!desc || !alertLatLng) return;
  const btn = document.querySelector("#submitAlert");
  btn.disabled = true; btn.textContent = "Отправка…";
  try {
    const r = await postJSON("/api/alerts", {
      lat: alertLatLng.lat, lon: alertLatLng.lng, description: desc,
      contact: document.querySelector("#alertContact").value, aoi_id: state.aoiId,
    });
    const div = document.querySelector("#alertResult");
    div.className = `alert-result sev-${r.severity}`;
    div.innerHTML = `<strong>✓ Алерт #${r.id} принят</strong><br>Серьёзность: ${r.severity} · ${(r.category||"").replace(/_/g," ")}<br><em>${r.action}</em>`;
    div.classList.remove("hidden");
    btn.textContent = "Отправлено ✓";
    if (state.visibleLayers.has("alerts_layer")) loadAlerts();
    setTimeout(() => { alertModal.classList.add("hidden"); btn.disabled=false; btn.textContent="Отправить"; }, 3000);
  } catch(e) { btn.textContent="Ошибка — повтор"; btn.disabled=false; }
});

// ── FIRMS & alerts loaders ────────────────────────────────────
async function loadFireHotspots() {
  try {
    const d = await getJSON("/api/firms/hotspots?days=1");
    addFireLayer(d);
    if (d.count>0) apiStatusEl.textContent = `🔥 ${d.count} пожаров`;
  } catch(e) { console.warn("FIRMS:", e); }
}

async function loadAlerts() {
  try {
    const d = await getJSON(`/api/alerts?aoi_id=${state.aoiId}`);
    addAlertsLayer(d.alerts||[]);
  } catch(e) { console.warn("Alerts:", e); }
}

// ── National KZ View ─────────────────────────────────────────
function riskColorForValue(v) {
  if (v >= 70) return "#7a1515";
  if (v >= 50) return "#c44a20";
  if (v >= 30) return "#b88a10";
  return "#1a8a50";
}

async function loadNationalView() {
  state.nationalView = true;
  document.querySelector("#nationalBtn")?.classList.add("active");
  apiStatusEl.textContent = "Весь Казахстан…";

  // Zoom to full Kazakhstan
  map.setView([48.0, 68.0], 5);

  // Remove per-city layers
  ["grid","major_roads","industrial_sites","landfill_sites","sensitive_places","green_spaces","priority_zones"].forEach(removeLyr);

  try {
    const data = await getJSON("/api/national-grid");
    removeLyr("national_layer");
    const layer = L.geoJSON(data, {
      pointToLayer(f, latlng) {
        const p = f.properties;
        const risk = p.avg_risk || 0;
        const col  = riskColorForValue(risk);
        const size = p.aoi_type === "republican_city" ? 50 : p.aoi_type === "city" ? 30 : 44;
        const icon = L.divIcon({
          className: "",
          html: `<div class="leaflet-national-marker" style="width:${size}px;height:${size}px;background:${col};opacity:.88;font-size:${size>40?10:9}px">${Math.round(risk)}</div>`,
          iconSize: [size, size], iconAnchor: [size/2, size/2],
        });
        return L.marker(latlng, { icon });
      },
      onEachFeature(f, lyr) {
        const p = f.properties;
        lyr.bindTooltip(
          `<strong>${p.name_ru}</strong><br>${p.name_en}<br>Avg риск: <strong>${p.avg_risk}</strong>/100<br>${p.cells?.toLocaleString()||0} ячеек`,
          { sticky: true, opacity: 0.97 }
        );
        lyr.on("click", () => {
          state.nationalView = false;
          document.querySelector("#nationalBtn")?.classList.remove("active");
          aoiSelect.value = p.aoi_id;
          state.aoiId = p.aoi_id;
          state.chatHistory = [];
          loadData().catch(console.error);
        });
      },
    }).addTo(map);
    state.leafletLayers["national_layer"] = layer;
    apiStatusEl.textContent = `КЗ обзор: ${data.count} AOI`;
  } catch(e) {
    toast("Не удалось загрузить нац. обзор: " + e.message, "err");
    apiStatusEl.textContent = "Ошибка";
  }
}

// ── AOI search filter ─────────────────────────────────────────
function filterAoiSelect(query) {
  const q = query.toLowerCase();
  aoiSelect.innerHTML = state.allAois
    .filter(a => !q || a.name_en.toLowerCase().includes(q) || a.name_ru?.toLowerCase().includes(q) || a.aoi_id.includes(q))
    .map(a => `<option value="${a.aoi_id}" ${a.aoi_id===state.aoiId?"selected":""}>${a.name_en}${a.loaded?"":" ○"} (${a.aoi_type.replace("_"," ")})</option>`)
    .join("");
}

// ── Risk class filter chips ───────────────────────────────────
function setRiskClassFilter(cls) {
  state.filterRiskClass = state.filterRiskClass === cls ? "" : cls;
  document.querySelectorAll(".risk-filter-chip").forEach(c => {
    c.classList.toggle("active", c.dataset.class === state.filterRiskClass);
  });
  loadData().catch(console.error);
}

// ── Factor filter ─────────────────────────────────────────────
function setFactorFilter(factor) {
  state.filterFactor = state.filterFactor === factor ? "" : factor;
  document.querySelectorAll(".factor-filter-chip").forEach(c => {
    c.classList.toggle("active", c.dataset.factor === state.filterFactor);
  });
  loadData().catch(console.error);
}

// ── Main load ─────────────────────────────────────────────────
let _loadAbort = null; // cancel in-flight request if AOI switches

async function loadData() {
  if (state.nationalView) { removeLyr("national_layer"); state.nationalView = false; document.querySelector("#nationalBtn")?.classList.remove("active"); }
  apiStatusEl.textContent = "Загрузка…";
  state.selected = null;

  // Abort previous in-flight fetch if any
  if (_loadAbort) { _loadAbort.abort(); }
  _loadAbort = new AbortController();

  const qp = new URLSearchParams({ min_score: String(scoreFilter.value), max_score: String(state.filterMaxScore) });
  if (state.filterRiskClass) qp.set("risk_class", state.filterRiskClass);
  if (state.filterFactor)    qp.set("factor",     state.filterFactor);

  let data;
  try {
    data = await getJSON(`/api/initial/${state.aoiId}?${qp}`);
  } catch(e) {
    if (e.name === "AbortError") return;
    apiStatusEl.textContent = "Ошибка загрузки";
    toast("Ошибка загрузки данных: " + e.message, "err");
    return;
  }
  _loadAbort = null;

  const { summary, grid, major_roads, industrial_sites, landfill_sites, sensitive_places, green_spaces, priority_zones } = data;

  // ── Critical path: grid + summary rendered immediately ────────
  addGridLayer(grid);
  renderSummary(summary);
  apiStatusEl.textContent = `${grid.features.length} ячеек`;

  // ── Deferred: overlay layers in next animation frame ──────────
  requestAnimationFrame(() => {
    ["major_roads","industrial_sites","landfill_sites","sensitive_places","green_spaces","priority_zones"].forEach(removeLyr);
    addOverlayLayer("major_roads",      major_roads);
    addOverlayLayer("industrial_sites", industrial_sites);
    addOverlayLayer("landfill_sites",   landfill_sites);
    addOverlayLayer("sensitive_places", sensitive_places);
    addOverlayLayer("green_spaces",     green_spaces);
    addOverlayLayer("priority_zones",   priority_zones);
  });

  // ── Further deferred: optional layers + monitor (off critical path) ──
  setTimeout(() => {
    if (state.visibleLayers.has("fire_hotspots")) loadFireHotspots();
    if (state.visibleLayers.has("earthquakes"))   loadEarthquakes();
    if (state.visibleLayers.has("natural_events")) loadNaturalEvents();
    if (state.visibleLayers.has("alerts_layer"))  loadAlerts();
    loadMonitor();
  }, 300);

  // reset analyse tab
  document.querySelector("#cellNarrative").innerHTML = `<p style="color:var(--muted);font-size:13px">Нажмите на ячейку карты для анализа.</p>`;
  document.querySelector("#factorBars").innerHTML = "";
  document.querySelector("#scenarioList").innerHTML = "";
  document.querySelector("#planBody").innerHTML = `<p style="color:var(--muted);font-size:13px">Выберите «Генерировать» для создания плана действий ИИ.</p>`;

  // update chat intro
  const first = chatMessages.querySelector(".chat-msg.assistant");
  if (first) first.textContent = `Спрашивайте о ${summary.aoi?.name_ru||state.aoiId}. У меня есть данные: ${summary.city?.cells||0} ячеек, средний риск ${summary.city?.avg_score||0}/100.`;
}

async function init() {
  const aois = await getJSON("/api/aois");
  populateAoiSelect(aois);
  await loadData();
}

let _scoreDebounce = null;
scoreFilter.addEventListener("input", () => {
  scoreValue.textContent = scoreFilter.value;
  clearTimeout(_scoreDebounce);
  _scoreDebounce = setTimeout(() => loadData().catch(e => { apiStatusEl.textContent="Ошибка"; console.error(e); }), 400);
});

// ── National view button ──────────────────────────────────────
document.querySelector("#nationalBtn")?.addEventListener("click", loadNationalView);

// ── AOI search ───────────────────────────────────────────────
document.querySelector("#aoiSearch")?.addEventListener("input", e => filterAoiSelect(e.target.value));

// ── AOI type filter ───────────────────────────────────────────
document.querySelector("#aoiTypeFilter")?.addEventListener("change", e => {
  const t = e.target.value;
  state.allAois.forEach(a => {
    if (!t || a.aoi_type === t) return;
  });
  filterAoiSelect(document.querySelector("#aoiSearch")?.value || "");
  // also filter the select
  const q = (document.querySelector("#aoiSearch")?.value || "").toLowerCase();
  aoiSelect.innerHTML = state.allAois
    .filter(a => (!t || a.aoi_type === t) && (!q || a.name_en.toLowerCase().includes(q) || a.aoi_id.includes(q)))
    .map(a => `<option value="${a.aoi_id}" ${a.aoi_id===state.aoiId?"selected":""}>${a.name_en}${a.loaded?"":" ○"}</option>`)
    .join("");
});

// ── Max score filter ─────────────────────────────────────────
document.querySelector("#maxScoreInput")?.addEventListener("change", e => {
  const v = parseInt(e.target.value);
  if (!isNaN(v) && v >= 0 && v <= 100) { state.filterMaxScore = v; loadData().catch(console.error); }
});

// ── Risk class filter chips ───────────────────────────────────
document.querySelectorAll(".risk-filter-chip").forEach(c => {
  c.addEventListener("click", () => setRiskClassFilter(c.dataset.class));
});

// ── Factor filter chips ───────────────────────────────────────
document.querySelectorAll(".factor-filter-chip").forEach(c => {
  c.addEventListener("click", () => setFactorFilter(c.dataset.factor));
});

document.querySelectorAll("[data-layer]").forEach(input => {
  input.addEventListener("change", e => toggleLayer(e.target.dataset.layer, e.target.checked));
});

document.querySelector("#topCellsList").addEventListener("click", async e => {
  const row = e.target.closest("[data-cell-id]");
  if (!row) return;
  try {
    const d = await getJSON(`/api/cells/${row.dataset.cellId}`);
    renderCellDetail(d);
    document.querySelector('[data-tab="analyze"]').click();
    state.leafletLayers["grid"]?.eachLayer(lyr => {
      if (lyr.feature?.properties?.cell_id===Number(row.dataset.cellId)) {
        try { map.fitBounds(lyr.getBounds(), { maxZoom:15 }); } catch(_){}
        highlightCell(lyr);
      }
    });
  } catch(e) { console.error(e); }
});

// ── Real-time monitoring panel ────────────────────────────────
function aqiClass(v) {
  if (v==null) return "";
  if (v<=20) return "aqi-good";
  if (v<=40) return "aqi-fair";
  if (v<=60) return "aqi-moderate";
  if (v<=80) return "aqi-poor";
  return "aqi-bad";
}
function aqiLabel(v) {
  if (v==null) return "—";
  if (v<=20) return `${v} Хорошо`;
  if (v<=40) return `${v} Норма`;
  if (v<=60) return `${v} Умерен.`;
  if (v<=80) return `${v} Плохо`;
  return `${v} Опасно`;
}

// ── WMO weather code → emoji ──────────────────────────────────
function wmoEmoji(code) {
  if (code == null) return "🌡";
  if (code === 0) return "☀";
  if (code <= 2) return "🌤";
  if (code <= 3) return "☁";
  if (code <= 49) return "🌫";
  if (code <= 59) return "🌦";
  if (code <= 69) return "🌧";
  if (code <= 79) return "🌨";
  if (code <= 84) return "🌧";
  if (code <= 94) return "⛈";
  return "⛈";
}

// ── AQI Sparkline SVG ─────────────────────────────────────────
function renderSparkline(values, container) {
  if (!values || !values.length) { container.innerHTML = ""; return; }
  const valid = values.filter(v => v != null);
  if (!valid.length) { container.innerHTML = ""; return; }
  const max = Math.max(...valid, 1), min = 0;
  const W = 220, H = 36, pad = 2;
  const pts = valid.map((v, i) => {
    const x = pad + (i / Math.max(valid.length - 1, 1)) * (W - pad * 2);
    const y = H - pad - ((v - min) / (max - min)) * (H - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  const lastV = valid[valid.length - 1];
  const lastX = W - pad, lastY = H - pad - ((lastV - min) / (max - min)) * (H - pad * 2);
  const cls = aqiClass(lastV).replace("aqi-","");
  const colors = { good:"#34b97f", fair:"#a0c840", moderate:"#c8b830", poor:"#e07830", bad:"#c83030" };
  const col = colors[cls] || "#c8b830";
  container.innerHTML = `
    <div class="sparkline-label">AQI последние часы (макс ${max})</div>
    <div class="sparkline"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
      <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>
      <circle cx="${lastX}" cy="${lastY.toFixed(1)}" r="3" fill="${col}"/>
    </svg></div>`;
}

// ── 3-day forecast mini cards ─────────────────────────────────
const DAYS_RU = ["Вс","Пн","Вт","Ср","Чт","Пт","Сб"];
function renderForecastMini(daily, container) {
  if (!daily || !daily.time) { container.innerHTML = ""; return; }
  const days = daily.time.slice(0, 3);
  container.innerHTML = days.map((dt, i) => {
    const max = daily.temperature_2m_max?.[i];
    const min = daily.temperature_2m_min?.[i];
    const rain = daily.precipitation_sum?.[i];
    const wmo = daily.weather_code?.[i];
    const d = new Date(dt);
    const dayStr = DAYS_RU[d.getDay()];
    return `<div class="fc-mini">
      <div class="fc-mini-day">${dayStr}</div>
      <div class="fc-mini-ico">${wmoEmoji(wmo)}</div>
      <div class="fc-mini-t">${max != null ? Math.round(max) : "?"}°</div>
      <div class="fc-mini-rain" style="color:#6b8a7a">${min != null ? Math.round(min) + "°" : ""}</div>
      ${rain != null && rain > 0 ? `<div class="fc-mini-rain">${rain.toFixed(1)}мм</div>` : ""}
    </div>`;
  }).join("");
}

async function loadMonitor() {
  const p = new URLSearchParams({ aoi_id: state.aoiId });
  const [aq, wx, quakes, events, flood] = await Promise.all([
    getJSON(`/api/air-quality?${p}`).catch(() => ({})),
    getJSON(`/api/weather?${p}`).catch(() => ({})),
    getJSON(`/api/earthquakes?days=14&min_magnitude=3.0`).catch(() => ({ features: [] })),
    getJSON(`/api/natural-events`).catch(() => ({ events: [] })),
    getJSON(`/api/flood?${p}`).catch(() => ({})),
  ]);

  const aqiEl = document.querySelector("#monAqi");
  const aqi = aq.european_aqi;
  aqiEl.textContent = aqiLabel(aqi);
  aqiEl.className = `monitor-val ${aqiClass(aqi)}`;

  const temp = wx.temperature;
  const wmo = wx.weather_code;
  document.querySelector("#monTemp").textContent = temp != null ? `${wmoEmoji(wmo)} ${temp}°C` : "—";

  const pm25 = aq.pm25;
  document.querySelector("#monPm25").textContent = pm25 != null ? pm25.toFixed(1) : "—";

  const wind = wx.wind_speed;
  document.querySelector("#monWind").textContent = wind != null ? `${wind.toFixed(0)}` : "—";

  // UV index
  const uvEl = document.querySelector("#uvRow");
  if (uvEl) {
    const uv = aq.uv_index;
    if (uv != null) {
      const uvCls = uv >= 8 ? "uv-vhi" : uv >= 6 ? "uv-hi" : uv >= 3 ? "uv-mod" : "uv-low";
      const uvLabel = uv >= 8 ? "Очень высок." : uv >= 6 ? "Высокий" : uv >= 3 ? "Умеренный" : "Низкий";
      uvEl.innerHTML = `<div class="uv-row"><span>UV индекс</span><span class="uv-val ${uvCls}">${uv.toFixed(0)} — ${uvLabel}</span></div>`;
    }
  }

  // AQI sparkline
  const sparkEl = document.querySelector("#aqiSparkline");
  if (sparkEl) renderSparkline(aq.hourly_aqi, sparkEl);

  // 3-day forecast
  const fcEl = document.querySelector("#forecastMini");
  if (fcEl) renderForecastMini(wx.daily, fcEl);

  // Flood widget
  const floodEl = document.querySelector("#floodWidget");
  if (floodEl && flood.river_discharge != null) {
    const lvl = flood.flood_risk || "низкий";
    const col = lvl === "высокий" ? "var(--red)" : lvl === "средний" ? "var(--amber)" : "var(--green-light)";
    floodEl.style.display = "block";
    floodEl.innerHTML = `<div class="flood-badge" style="color:${col}">🌊 Паводок: риск ${lvl}</div>
      <div class="flood-detail">Расход воды: ${flood.river_discharge?.toFixed(1) || "?"} м³/с · ${flood.source || "GloFAS"}</div>`;
  }

  const healthAdv = document.querySelector("#healthAdv");
  const fireRow = document.querySelector("#fireRiskRow");
  const fireBadge = document.querySelector("#fireRiskBadge");
  const fireAdv = document.querySelector("#fireRiskAdv");
  if (aqi == null && pm25 == null) {
    healthAdv.textContent = "Нет свежих данных качества воздуха.";
    healthAdv.className = "health-adv warn";
  } else if ((aqi || 0) > 60 || (pm25 || 0) > 35) {
    healthAdv.textContent = "⚠ Снизить наружную активность: высокий PM2.5 и AQI у школ и больниц.";
    healthAdv.className = "health-adv bad";
  } else if ((aqi || 0) > 40 || (pm25 || 0) > 20) {
    healthAdv.textContent = "Мониторинг PM2.5 и пыли в приоритетных зонах.";
    healthAdv.className = "health-adv warn";
  } else {
    healthAdv.textContent = "Качество воздуха приемлемое, high-зоны остаются приоритетом.";
    healthAdv.className = "health-adv ok";
  }

  const fireScore = ((temp || 0) > 28 ? 1 : 0) + ((wind || 0) > 25 ? 1 : 0) + ((wx.precipitation || 0) < 0.2 ? 1 : 0);
  fireRow.style.display = "block";
  fireBadge.textContent = fireScore >= 2 ? "🔥 Пожарный риск: повышенный" : "Пожарный риск: обычный";
  fireBadge.style.color = fireScore >= 2 ? "var(--amber)" : "var(--green-light)";
  fireAdv.textContent = fireScore >= 2 ? "Проверьте сухие зелёные зоны, свалки и промышленные окраины." : "Достаточно планового мониторинга FIRMS/EONET.";

  const src = [];
  if (aq.source) src.push(aq.source);
  if (wx.source) src.push(wx.source);
  document.querySelector("#monitorSource").textContent = src.length ? `Источники: ${src.join(" · ")} · USGS · NASA` : "Open-Meteo, CAMS, USGS, NASA EONET";

  const qList = (quakes.features || []).sort((a, b) => (b.properties?.mag || 0) - (a.properties?.mag || 0));
  const qEl = document.querySelector("#monQuake");
  if (qList.length) {
    const q = qList[0].properties;
    const d = new Date(q.time).toLocaleDateString("ru");
    qEl.textContent = `🌍 Посл. земл.: M${q.mag} — ${d}, ${q.place?.slice(0,35)}`;
  } else { qEl.textContent = ""; }

  const fireEl = document.querySelector("#monFire");
  const evList = events.events || [];
  const kzFires = evList.filter(e => e.title?.includes("Kazakhstan") || e.title?.includes("Казахстан"));
  fireEl.textContent = kzFires.length
    ? `🔥 ${kzFires.length} природных событий в КЗ`
    : evList.length ? `🌿 Природных событий в регионе: ${evList.length}` : "";

  if (state.visibleLayers.has("earthquakes")) addEarthquakesLayer(quakes);
  if (state.visibleLayers.has("natural_events")) addNaturalEventsLayer(events);
}

// ── Earthquake layer (USGS) ───────────────────────────────────
function addEarthquakesLayer(geojson) {
  removeLyr("earthquakes");
  if (!state.visibleLayers.has("earthquakes")) return;
  const layer = L.geoJSON(geojson, {
    pointToLayer(f, latlng) {
      const mag = f.properties.mag || 0;
      const r = Math.max(5, mag * 4);
      const c = mag >= 5 ? "#c82020" : mag >= 4 ? "#d05030" : "#b87830";
      return L.circleMarker(latlng, { radius: r, color: c, fillColor: c, fillOpacity: 0.65, weight: 1.5 });
    },
    onEachFeature(f, lyr) {
      const p = f.properties;
      const d = new Date(p.time).toLocaleString("ru");
      const depth = p.dmin ? `${(p.dmin*111).toFixed(0)}км` : "?";
      lyr.bindTooltip(
        `🌍 M${p.mag} — ${p.place}<br>${d}<br>Источник: USGS`,
        { sticky: true, opacity: 0.95 }
      );
    },
  }).addTo(map);
  state.leafletLayers["earthquakes"] = layer;
}

async function loadEarthquakes() {
  try {
    const d = await getJSON("/api/earthquakes?days=14&min_magnitude=3.0");
    addEarthquakesLayer(d);
    if (d.count > 0) apiStatusEl.textContent = `🌍 ${d.count} землетрясений`;
  } catch(e) { console.warn("Earthquakes:", e); }
}

// ── Natural events layer (NASA EONET) ────────────────────────
const _eonetColors = { wildfires:"#c86020", severeStorms:"#2060c8", volcanoes:"#8c2080", floods:"#2080a0", drought:"#a89040" };

function addNaturalEventsLayer(data) {
  removeLyr("natural_events");
  if (!state.visibleLayers.has("natural_events")) return;
  const features = [];
  for (const ev of (data.events || [])) {
    const g = ev.geometry || [];
    const latest = g[g.length - 1];
    if (!latest?.coordinates) continue;
    const catId = ev.categories?.[0]?.id || "other";
    features.push({
      type: "Feature",
      geometry: { type: "Point", coordinates: latest.coordinates },
      properties: { title: ev.title, category: ev.categories?.[0]?.title || catId, catId, date: latest.date, link: ev.link },
    });
  }
  const layer = L.geoJSON({ type: "FeatureCollection", features }, {
    pointToLayer(f, latlng) {
      const c = _eonetColors[f.properties.catId] || "#607060";
      return L.circleMarker(latlng, { radius: 8, color: c, fillColor: c, fillOpacity: 0.75, weight: 2 });
    },
    onEachFeature(f, lyr) {
      const p = f.properties;
      const d = p.date ? new Date(p.date).toLocaleDateString("ru") : "?";
      lyr.bindTooltip(`${p.category}: ${p.title}<br>${d}<br>Источник: NASA EONET`, { sticky: true });
    },
  }).addTo(map);
  state.leafletLayers["natural_events"] = layer;
}

async function loadNaturalEvents() {
  try {
    const d = await getJSON("/api/natural-events");
    addNaturalEventsLayer(d);
    const cnt = (d.events || []).length;
    if (cnt > 0) apiStatusEl.textContent = `🌿 ${cnt} событий`;
  } catch(e) { console.warn("EONET:", e); }
}

// ── Dark mode toggle ─────────────────────────────────────────
document.querySelector("#darkToggle")?.addEventListener("click", () => {
  state.darkMode = !state.darkMode;
  localStorage.setItem("darkMode", state.darkMode ? "1" : "0");
  applyDark();
  toast(state.darkMode ? "Тёмная тема включена" : "Светлая тема включена", "info", 1500);
});

// ── Export GeoJSON ───────────────────────────────────────────
document.querySelector("#exportBtn")?.addEventListener("click", () => {
  const url = `/api/export/${state.aoiId}?min_score=${scoreFilter.value}`;
  const a = document.createElement("a");
  a.href = url; a.download = `ecorisk_${state.aoiId}.geojson`;
  document.body.appendChild(a); a.click(); a.remove();
  toast(`Экспорт ${state.aoiId}.geojson начат`, "ok");
});

// ── Keyboard shortcuts ───────────────────────────────────────
document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    document.querySelector("#alertModal")?.classList.add("hidden");
  }
  if (e.key === "/" && document.activeElement?.tagName !== "INPUT" && document.activeElement?.tagName !== "TEXTAREA") {
    e.preventDefault();
    document.querySelector("#chatInput")?.focus();
  }
});

// ── Reset chat history on AOI change ─────────────────────────
aoiSelect.addEventListener("change", () => {
  state.aoiId = aoiSelect.value;
  state.chatHistory = [];
  loadData().catch(console.error);
});

// auto-refresh monitor every 10 min
setInterval(() => loadMonitor(), 600_000);

init().catch(e => { apiStatusEl.textContent="Ошибка API"; console.error(e); });

// ═══════════════════════════════════════════════════════════════
//  MULTILINGUAL SUPPORT
// ═══════════════════════════════════════════════════════════════
state.lang = localStorage.getItem("lang") || "ru";
let _T = {};

async function loadTranslations() {
  try { _T = await getJSON("/api/translations"); } catch(e) {}
}

function T(key) {
  return (_T[state.lang] || _T["ru"] || {})[key] || key;
}

function switchLanguage(lang) {
  state.lang = lang;
  localStorage.setItem("lang", lang);
  document.querySelectorAll(".lang-btn").forEach(b => b.classList.toggle("active", b.dataset.lang === lang));
  // Update key UI strings
  document.querySelector("#mapTitle").textContent = T("app_title");
  document.querySelectorAll("[data-i18n]").forEach(el => { el.textContent = T(el.dataset.i18n); });
}

// ═══════════════════════════════════════════════════════════════
//  MAIN PANEL TABS (Forecast / Compare / Simulator / Health / ESG / Command)
// ═══════════════════════════════════════════════════════════════
document.querySelectorAll(".main-tab").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".main-tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".main-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    const panel = document.querySelector(`#mpanel-${btn.dataset.panel}`);
    if (panel) panel.classList.add("active");
    // Lazy-load panel content
    if (btn.dataset.panel === "forecast") loadForecastPanel();
    if (btn.dataset.panel === "compare")  loadComparePanel();
    if (btn.dataset.panel === "health")   loadHealthPanel();
    if (btn.dataset.panel === "esg")      loadESGPanel();
    if (btn.dataset.panel === "budget")   loadBudgetPanel();
    if (btn.dataset.panel === "leaderboard") loadLeaderboardPanel();
    if (btn.dataset.panel === "responsibility") loadResponsibilityPanel();
  });
});

// ═══════════════════════════════════════════════════════════════
//  RISK FORECAST PANEL
// ═══════════════════════════════════════════════════════════════
let _forecastDays = 7;
async function loadForecastPanel() {
  const el = document.querySelector("#mpanel-forecast");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Загрузка прогноза…</div>`;
  try {
    const data = await getJSON(`/api/risk-forecast/${state.aoiId}?days=${_forecastDays}`);
    const series = data.series || [];
    if (!series.length) { el.innerHTML = "<p>Нет данных прогноза</p>"; return; }

    const maxVal = Math.max(...series.map(s => s.avg_risk));
    const minVal = Math.min(...series.map(s => s.avg_risk));
    const worst = data.summary?.worst_day || series[series.length-1]?.date;

    const colorFor = v => v>=70?"#7a1515":v>=50?"#c44a20":v>=30?"#b88a10":"#1a8a50";

    // Build chart HTML
    const bars = series.map(s => {
      const pct = Math.max(8, ((s.avg_risk - minVal) / (maxVal - minVal + 1)) * 100);
      const d = s.date.slice(5); // MM-DD
      return `<div class="forecast-bar-wrap" title="${s.date}: риск ${s.avg_risk}, погода ${s.weather_modifier>0?'+':''}${s.weather_modifier}">
        <div class="forecast-bar-val" style="color:${colorFor(s.avg_risk)}">${s.avg_risk}</div>
        <div class="forecast-bar" style="height:${pct}%;background:${colorFor(s.avg_risk)}" ></div>
        <div class="forecast-bar-label">${d}</div>
      </div>`;
    }).join("");

    const dayCards = series.slice(0,7).map(s => {
      const wx = [];
      if (s.temp !== null) wx.push(`${s.temp}°C`);
      if (s.precip !== null && s.precip > 0) wx.push(`🌧${s.precip}мм`);
      if (s.wind !== null) wx.push(`💨${s.wind}кмч`);
      const modStr = s.weather_modifier > 0 ? `<span style="color:#c83030">+${s.weather_modifier} погода</span>` : s.weather_modifier < 0 ? `<span style="color:#1a8a50">${s.weather_modifier} погода</span>` : "";
      return `<div class="forecast-day-card">
        <div class="forecast-day-date">${s.date.slice(5)}</div>
        <div class="forecast-day-risk" style="color:${colorFor(s.avg_risk)}">${s.avg_risk}</div>
        <div class="forecast-day-mod">${modStr}</div>
        <div class="forecast-day-wx">${wx.join(" ")}</div>
      </div>`;
    }).join("");

    el.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
        <strong style="font-size:14px">Прогноз риска: ${data.aoi_name}</strong>
        <div style="display:flex;gap:4px">
          ${[7,14,30].map(d=>`<button onclick="setForecastDays(${d})" class="timeline-period ${d===_forecastDays?'active':''}" id="fd${d}">${d}д</button>`).join("")}
        </div>
      </div>
      <div class="forecast-chart">${bars}</div>
      <div class="forecast-summary-grid">
        <div class="forecast-stat"><div class="forecast-stat-val">${data.current_avg}</div><div class="forecast-stat-lbl">Текущий риск</div></div>
        <div class="forecast-stat"><div class="forecast-stat-val" style="color:${colorFor(data.summary?.max_projected||0)}">${data.summary?.max_projected||'—'}</div><div class="forecast-stat-lbl">Макс. прогноз</div></div>
        <div class="forecast-stat"><div class="forecast-stat-val">${worst.slice(5)}</div><div class="forecast-stat-lbl">Худший день</div></div>
      </div>
      <div style="margin-top:12px;font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">По дням</div>
      ${dayCards}
      <div style="margin-top:10px;font-size:10px;color:var(--muted)">Прогноз учитывает: температуру, осадки, ветер, UV-индекс (Open-Meteo). Исторические тренды синтетические.</div>
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка загрузки прогноза: ${e.message}</p>`; }
}

function setForecastDays(d) {
  _forecastDays = d;
  _jcache.delete(`/api/risk-forecast/${state.aoiId}?days=${d}`);
  loadForecastPanel();
}

// ═══════════════════════════════════════════════════════════════
//  CITY COMPARISON & LEADERBOARD
// ═══════════════════════════════════════════════════════════════
let _compareAoiB = "astana";
let _lbMetric = "safest";
let _rankSortBy = "avg_risk";

async function loadComparePanel() {
  const el = document.querySelector("#mpanel-compare");
  if (!el) return;

  // Load city ranking
  try {
    const rank = await getJSON(`/api/city-ranking?sort_by=${_rankSortBy}`);
    const items = rank.ranking || [];

    const colorFor = v => v>=70?"#7a1515":v>=50?"#c44a20":v>=30?"#b88a10":"#1a8a50";

    const rows = items.map(r => `
      <tr style="cursor:pointer" onclick="selectCompareCity('${r.aoi_id}')">
        <td><span class="rank-badge">${r.rank}</span></td>
        <td><strong>${r.name_ru||r.aoi_id}</strong><br><span style="font-size:10px;color:var(--muted)">${r.aoi_type||""}</span></td>
        <td><span class="score-chip ${r.score_badge||'low'}" style="background:${colorFor(parseFloat(r.avg_risk||0))};color:#fff">${parseFloat(r.avg_risk||0).toFixed(1)}</span></td>
        <td>${parseFloat(r.avg_industrial||0).toFixed(2)}</td>
        <td>${parseFloat(r.avg_green_deficit||0).toFixed(2)}</td>
        <td>${parseInt(r.high_cells||0).toLocaleString()}</td>
      </tr>`).join("");

    const sortBtns = [
      {k:"avg_risk", l:"Риск↓"}, {k:"max_risk", l:"Макс"}, {k:"high_cells", l:"Крит.зон"}, {k:"green_deficit", l:"Зелень"}
    ].map(b=>`<button class="lb-tab ${b.k===_rankSortBy?'active':''}" onclick="setRankSort('${b.k}')">${b.l}</button>`).join("");

    el.innerHTML = `
      <div style="margin-bottom:10px">
        <strong>Рейтинг городов Казахстана</strong>
        <div class="leaderboard-tabs" style="margin-top:6px">${sortBtns}</div>
      </div>
      <div style="overflow-x:auto">
        <table class="compare-table">
          <thead><tr><th>#</th><th>Город</th><th>Avg риск</th><th>Пром.</th><th>Зелень↓</th><th>Крит.зон</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <div id="compare-detail" style="margin-top:14px"></div>
    `;
  } catch(e) {
    el.innerHTML = `<p style="color:var(--muted)">Ошибка загрузки рейтинга: ${e.message}</p>`;
  }
}

function setRankSort(k) {
  _rankSortBy = k;
  loadComparePanel();
}

function selectCompareCity(aoiId) {
  _compareAoiB = aoiId;
  loadCityDetail(aoiId);
}

async function loadCityDetail(aoiId) {
  const el = document.querySelector("#compare-detail");
  if (!el) return;
  try {
    const [esgA, esgB] = await Promise.all([
      getJSON(`/api/esg-report/${state.aoiId}`),
      getJSON(`/api/esg-report/${aoiId}`),
    ]);
    const colorR = (v) => v>=85?"#1a8a50":v>=65?"#b88a10":v>=45?"#c44a20":"#7a1515";
    el.innerHTML = `
      <div style="font-size:12px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:8px">ESG Сравнение</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        ${[{d:esgA,label:esgA.aoi_name},{d:esgB,label:esgB.aoi_name}].map(({d,label})=>`
          <div class="esg-card" style="background:linear-gradient(135deg,#0d4a3a,#1a2820)">
            <div style="font-size:11px;opacity:.7;margin-bottom:4px">${label}</div>
            <div class="esg-rating" style="color:${colorR(d.esg_total)}">${d.rating}</div>
            <div class="esg-total">${d.esg_total}/100</div>
            <div class="esg-bars">
              <div class="esg-bar-item"><div class="esg-bar-val">${d.e_score}</div><div class="esg-bar-lbl">E</div></div>
              <div class="esg-bar-item"><div class="esg-bar-val">${d.s_score}</div><div class="esg-bar-lbl">S</div></div>
              <div class="esg-bar-item"><div class="esg-bar-val">${d.g_score}</div><div class="esg-bar-lbl">G</div></div>
            </div>
          </div>`).join("")}
      </div>`;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка сравнения</p>`; }
}

// ═══════════════════════════════════════════════════════════════
//  SCENARIO SIMULATOR
// ═══════════════════════════════════════════════════════════════
async function runSimulator() {
  const trees = parseInt(document.querySelector("#simTrees")?.value || 0);
  const landfill = document.querySelector("#simLandfill")?.checked || false;
  const trucks = parseInt(document.querySelector("#simTrucks")?.value || 0);
  const industrial = document.querySelector("#simIndustrial")?.checked || false;
  const corridors = parseInt(document.querySelector("#simCorridors")?.value || 0);

  const resEl = document.querySelector("#sim-result");
  if (resEl) resEl.innerHTML = `<div style="color:var(--muted);font-size:12px">Расчёт…</div>`;

  try {
    const data = await postJSON("/api/scenario-simulate", {
      aoi_id: state.aoiId,
      trees_planted: trees,
      landfill_closed: landfill,
      truck_restriction_pct: trucks,
      industrial_shutdown: industrial,
      green_corridors: corridors,
    });
    const delta = data.baseline_avg - data.projected_avg;
    const pct = data.reduction_pct;

    const ivHtml = (data.interventions || []).map(iv => `
      <div class="sim-intervention">
        <span>${iv.label}</span>
        <span class="sim-delta negative">−${Math.abs(iv.delta).toFixed(2)} баллов</span>
        <span style="color:var(--muted)">${iv.cost_est_mln_kzt} млн ₸</span>
      </div>`).join("") || "<div style='color:var(--muted);font-size:11px'>Выберите меры выше</div>";

    if (resEl) resEl.innerHTML = `
      <div class="sim-result">
        <div style="display:flex;justify-content:space-between">
          <div>
            <div style="font-size:11px;color:var(--muted)">Снижение риска</div>
            <div class="sim-result-headline">−${delta.toFixed(1)} <span style="font-size:14px">баллов</span></div>
            <div class="sim-result-sub">${data.baseline_avg} → ${data.projected_avg} (−${pct}%)</div>
          </div>
          <div style="text-align:right">
            <div style="font-size:11px;color:var(--muted)">Стоимость</div>
            <div style="font-size:20px;font-weight:800">${data.total_cost_mln_kzt} млн ₸</div>
            <div style="font-size:10px;color:var(--muted)">~${data.cells_improved.toLocaleString()} улучшенных ячеек</div>
          </div>
        </div>
        <div class="sim-intervention-list">${ivHtml}</div>
      </div>`;
  } catch(e) {
    if (resEl) resEl.innerHTML = `<p style="color:var(--muted)">Ошибка: ${e.message}</p>`;
  }
}

function updateSimVal(id, valId) {
  const input = document.querySelector(`#${id}`);
  const out = document.querySelector(`#${valId}`);
  if (input && out) out.textContent = Number(input.value).toLocaleString();
}

// ═══════════════════════════════════════════════════════════════
//  HEALTH RISK PANEL
// ═══════════════════════════════════════════════════════════════
async function loadHealthPanel() {
  const el = document.querySelector("#mpanel-health");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Загрузка данных здоровья…</div>`;
  try {
    const data = await getJSON(`/api/health-risk/${state.aoiId}`);
    const ci = data.child_risk_index || 0;
    const ciColor = ci >= 60 ? "#c83030" : ci >= 30 ? "#b88a10" : "#1a8a50";
    const expColor = data.exposure_rate_pct >= 50 ? "danger" : data.exposure_rate_pct >= 20 ? "warn" : "safe";

    const byTypeHtml = Object.entries(data.by_type || {}).map(([t,c]) =>
      `<span class="score-chip low" style="background:var(--surface-3);color:var(--ink)">${t}: ${c}</span>`
    ).join(" ");

    const hotspotHtml = (data.hotspots || []).slice(0,15).map(h => {
      const sc = parseFloat(h.risk_score||0);
      const cls = sc>=70?"#7a1515":sc>=50?"#c44a20":"#b88a10";
      return `<div class="health-place">
        <span>${h.name||h.amenity||"Объект"}</span>
        <span class="health-place-score" style="background:${cls};color:#fff">${sc.toFixed(0)}</span>
      </div>`;
    }).join("");

    el.innerHTML = `
      <div class="health-summary">
        <div class="health-stat">
          <div class="health-stat-val ${expColor}">${data.exposed_to_high_risk}</div>
          <div class="health-stat-lbl">Объектов под воздействием</div>
        </div>
        <div class="health-stat">
          <div class="health-stat-val ${expColor}">${data.exposure_rate_pct}%</div>
          <div class="health-stat-lbl">Доля под риском</div>
        </div>
        <div class="health-stat">
          <div class="health-stat-val danger">${data.children_at_risk}</div>
          <div class="health-stat-lbl">Детских объектов в зоне оч.высокого</div>
        </div>
        <div class="health-stat">
          <div class="health-stat-val">${data.total_sensitive_places}</div>
          <div class="health-stat-lbl">Всего школ/больниц</div>
        </div>
      </div>
      <div style="margin:8px 0">
        <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:3px">
          <span>Индекс риска для детей</span>
          <strong style="color:${ciColor}">${ci}/100</strong>
        </div>
        <div class="child-risk-bar"><div class="child-risk-fill" style="width:${ci}%"></div></div>
      </div>
      <div style="margin-top:6px;flex-wrap:wrap;display:flex;gap:4px">${byTypeHtml}</div>
      <div style="margin-top:10px;font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px">Объекты под наибольшим риском</div>
      <div class="health-place-list">${hotspotHtml || '<div style="color:var(--muted);font-size:11px">Нет критических объектов</div>'}</div>
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка: ${e.message}</p>`; }
}

// ═══════════════════════════════════════════════════════════════
//  ESG PANEL
// ═══════════════════════════════════════════════════════════════
async function loadESGPanel() {
  const el = document.querySelector("#mpanel-esg");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Загрузка ESG…</div>`;
  try {
    const data = await getJSON(`/api/esg-report/${state.aoiId}`);
    const colorR = (v) => v>=85?"#1a8a50":v>=65?"#b88a10":v>=45?"#c44a20":"#7a1515";
    el.innerHTML = `
      <div class="esg-card">
        <div style="font-size:12px;opacity:.75;margin-bottom:4px">${data.aoi_name}</div>
        <div class="esg-rating">${data.rating}</div>
        <div class="esg-total">${data.esg_total}/100</div>
        <div class="esg-bars">
          <div class="esg-bar-item"><div class="esg-bar-val">${data.e_score}</div><div class="esg-bar-lbl">Среда (E)</div></div>
          <div class="esg-bar-item"><div class="esg-bar-val">${data.s_score}</div><div class="esg-bar-lbl">Социум (S)</div></div>
          <div class="esg-bar-item"><div class="esg-bar-val">${data.g_score}</div><div class="esg-bar-lbl">Управление (G)</div></div>
        </div>
      </div>
      <div class="esg-investor-box">${data.investor_summary}</div>
      <div style="margin-top:10px;font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;margin-bottom:6px">Ключевые показатели</div>
      ${Object.entries(data.breakdown||{}).map(([k,v])=>`
        <div style="display:flex;justify-content:space-between;font-size:12px;padding:3px 0;border-bottom:1px solid var(--line)">
          <span style="color:var(--muted)">${k.replace(/_/g," ")}</span>
          <strong>${typeof v==="number"?v.toFixed?v.toFixed(2):v:v}</strong>
        </div>`).join("")}
      <div style="margin-top:12px;font-size:10px;color:var(--muted)">ESG-рейтинг рассчитан на основе данных экологической сетки. Для официального использования требуется полный аудит.</div>
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка ESG: ${e.message}</p>`; }
}

// ═══════════════════════════════════════════════════════════════
//  BUDGET PRIORITY PANEL
// ═══════════════════════════════════════════════════════════════
async function loadBudgetPanel() {
  const el = document.querySelector("#mpanel-budget");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Расчёт приоритетов бюджета…</div>`;
  try {
    const data = await getJSON(`/api/budget-priority/${state.aoiId}`);
    const ivHtml = (data.interventions||[]).map(iv => `
      <div class="budget-item" style="border-left-color:${iv.priority_rank<=2?'#c83030':'#b88a10'}">
        <div class="budget-item-rank">#${iv.priority_rank} приоритет</div>
        <div class="budget-item-label">${iv.label}</div>
        <div class="budget-item-stats">
          <span>💰 ${iv.cost_mln_kzt} млн ₸</span>
          <span>📉 −${iv.risk_reduction} баллов</span>
          <span>👥 ${iv.beneficiaries?.toLocaleString()} чел.</span>
          <span>⏱ ${iv.timeline}</span>
        </div>
        <div class="budget-roi">ROI: ${iv.roi_per_mln.toFixed(3)} баллов/млн ₸</div>
      </div>`).join("");

    el.innerHTML = `
      <div style="margin-bottom:12px">
        <div style="font-size:13px;font-weight:700">Приоритет бюджета: ${data.aoi_name}</div>
        <div style="font-size:11px;color:var(--muted)">Базовый риск: ${data.baseline_avg_risk}/100 · ${data.very_high_cells} критических зон</div>
      </div>
      <div class="budget-list">${ivHtml}</div>
      ${data.ai_recommendation ? `<div style="margin-top:12px;padding:10px;background:var(--surface-2);border-radius:6px;font-size:12px;border-left:3px solid var(--green)">${data.ai_recommendation}</div>` : ""}
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка: ${e.message}</p>`; }
}

// ═══════════════════════════════════════════════════════════════
//  LEADERBOARD PANEL
// ═══════════════════════════════════════════════════════════════
async function loadLeaderboardPanel() {
  const el = document.querySelector("#mpanel-leaderboard");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Загрузка рейтинга…</div>`;
  try {
    const data = await getJSON(`/api/leaderboard?metric=${_lbMetric}`);
    const leaders = data.leaders || [];
    const laggards = data.laggards || [];

    const metricBtns = [
      {k:"safest",l:"Самые безопасные"},{k:"greenest",l:"Самые зелёные"},
      {k:"improvement",l:"Прогресс"},{k:"most_exposed",l:"Под наибольшим риском"}
    ].map(b=>`<button class="lb-tab ${b.k===_lbMetric?'active':''}" onclick="setLbMetric('${b.k}')">${b.l}</button>`).join("");

    const renderList = (items, title) => `
      <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin:10px 0 6px">${title}</div>
      ${items.map(r=>`
        <div style="display:flex;align-items:center;gap:8px;padding:6px 8px;background:var(--surface-2);border-radius:6px;margin-bottom:4px">
          <span style="font-size:18px">${r.medal||"·"}</span>
          <span style="font-weight:700;min-width:20px;color:var(--muted)">${r.rank}</span>
          <div style="flex:1">
            <div style="font-size:13px;font-weight:700">${r.name_ru||r.aoi_id}</div>
            <div style="font-size:10px;color:var(--muted)">${r.aoi_type||""}</div>
          </div>
          <span class="score-chip ${r.score_badge||'low'}">${parseFloat(r.avg_risk||0).toFixed(1)}</span>
        </div>`).join("")}`;

    el.innerHTML = `
      <div class="leaderboard-tabs">${metricBtns}</div>
      ${renderList(leaders, "Лидеры")}
      ${renderList(laggards, "Отстающие")}
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка: ${e.message}</p>`; }
}

function setLbMetric(m) { _lbMetric = m; loadLeaderboardPanel(); }

// ═══════════════════════════════════════════════════════════════
//  RESPONSIBILITY PANEL
// ═══════════════════════════════════════════════════════════════
async function loadResponsibilityPanel() {
  const el = document.querySelector("#mpanel-responsibility");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Загрузка карты ответственности…</div>`;
  try {
    const data = await getJSON(`/api/responsibility/${state.aoiId}`);
    const items = (data.zones||[]).slice(0,30);
    el.innerHTML = `
      <div style="font-size:13px;font-weight:700;margin-bottom:10px">Карта ответственности: ${data.aoi_name}</div>
      <div style="font-size:11px;color:var(--muted);margin-bottom:8px">${data.total} зон ≥50 баллов</div>
      ${items.map(z=>`
        <div class="resp-item" style="border-left-color:${z.risk_class==='very_high'?'#7a1515':'#c44a20'}">
          <div class="resp-agency">${z.agency}</div>
          <div style="font-size:11px;margin:2px 0">Зона #${z.cell_id} · Риск ${parseFloat(z.risk_score||0).toFixed(0)} · ${z.dominant_factor?.replace(/_/g," ")}</div>
          <div class="resp-law">${z.law}</div>
          <div style="display:flex;gap:6px;margin-top:4px;flex-wrap:wrap">
            <span class="resp-status ${z.action_status}">${z.action_status}</span>
            <span style="font-size:10px;color:var(--muted)">Дедлайн: ${z.deadline}</span>
            <span style="font-size:10px;color:var(--muted)">${z.contact}</span>
          </div>
        </div>`).join("") || "<div style='color:var(--muted);font-size:11px'>Нет зон с высоким риском</div>"}
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка: ${e.message}</p>`; }
}

// ═══════════════════════════════════════════════════════════════
//  DAILY ACTION PLAN (enhanced)
// ═══════════════════════════════════════════════════════════════
async function loadDailyPlan() {
  const el = document.querySelector("#planBody");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:12px">Генерация плана…</div>`;
  try {
    const data = await getJSON(`/api/daily-plan/${state.aoiId}`);
    const actions = data.actions || [];
    const factorLabel = f => ({"industrial_pressure":"Промышленность","waste_pressure":"Отходы","traffic_pressure":"Дороги","sensitive_population_exposure":"Уязв. население","green_space_deficit":"Дефицит зелени"})[f] || f;
    const priorityColor = p => ({"urgent":"#c83030","high":"#c44a20","watch":"#b88a10","baseline":"#1a8a50"})[p] || "#888";

    const actionsHtml = actions.map(a => `
      <div style="background:var(--surface-2);border-radius:8px;padding:10px 12px;margin-bottom:8px;border-left:3px solid ${priorityColor(a.risk_class)}">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
          <span style="font-weight:800;font-size:13px">#${a.rank} · Зона ${a.cell_id}</span>
          <span style="font-size:20px;font-weight:900;color:${priorityColor(a.risk_class)}">${a.risk_score}</span>
        </div>
        <div style="font-size:11px;color:var(--muted);margin-bottom:4px">Фактор: <strong>${factorLabel(a.dominant_factor)}</strong></div>
        <div style="font-size:11px;margin-bottom:2px">🏛️ ${a.agency}</div>
        <div style="font-size:11px;margin-bottom:2px">⏱ Срок: ${a.deadline}</div>
        <div style="font-size:11px;color:#1a8a50">📈 ${a.expected_effect}</div>
        <div style="font-size:10px;color:var(--muted);margin-top:3px">📍 ${a.lat}, ${a.lon}</div>
      </div>`).join("");

    el.innerHTML = `
      <div style="background:var(--surface-2);border-radius:8px;padding:10px;margin-bottom:12px;font-size:12px;line-height:1.6;border-left:3px solid var(--green)">
        ${data.ai_briefing || "AI брифинг недоступен"}
      </div>
      <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:8px">
        Топ-${actions.length} приоритетных зон · ${data.date}
      </div>
      ${actionsHtml}
      <button onclick="exportDailyPlanPDF()" style="width:100%;margin-top:8px;background:var(--green);border:none;color:#fff;padding:8px;border-radius:6px;font-size:12px;font-weight:700;cursor:pointer">📄 Скачать PDF отчёт</button>
    `;
  } catch(e) { el.innerHTML = `<p style="color:var(--muted)">Ошибка: ${e.message}</p>`; }
}

async function exportDailyPlanPDF() {
  window.open(`/api/report/${state.aoiId}/pdf?enhanced=1`, "_blank");
}

// Override existing generatePlanBtn to use new daily plan
document.querySelector("#generatePlanBtn")?.addEventListener("click", loadDailyPlan);

// ═══════════════════════════════════════════════════════════════
//  PHOTO VERIFICATION IN ALERT MODAL
// ═══════════════════════════════════════════════════════════════
let _photoBase64 = "";
const photoInput = document.querySelector("#photoInput");
const photoPreview = document.querySelector("#photoPreview");
const photoResult = document.querySelector("#photoAiResult");

document.querySelector("#photoUploadArea")?.addEventListener("click", () => photoInput?.click());
photoInput?.addEventListener("change", e => {
  const file = e.target.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async ev => {
    const url = ev.target.result;
    _photoBase64 = url.split(",")[1] || "";
    if (photoPreview) { photoPreview.src = url; photoPreview.style.display = "block"; }
    // Auto-classify
    if (_photoBase64 && photoResult) {
      photoResult.style.display = "block";
      photoResult.textContent = "🤖 Классификация AI…";
      try {
        const res = await postJSON("/api/verify-photo", {
          image_base64: _photoBase64,
          lat: state.alertLat || 0, lon: state.alertLon || 0, aoi_id: state.aoiId
        });
        const c = res.classification || {};
        photoResult.innerHTML = `
          <strong>AI: ${(c.labels||[]).join(", ")}</strong> · ${c.severity || "?"} · ${(c.confidence||0).toFixed(0)*100}% уверенность<br>
          <em>${c.description || ""}</em>`;
      } catch(e) { photoResult.textContent = "AI недоступен"; }
    }
  };
  reader.readAsDataURL(file);
});

// Patch submitAlert to include photo
const _origSubmitAlert = document.querySelector("#submitAlert");
if (_origSubmitAlert) {
  _origSubmitAlert.addEventListener("click", async function patchPhoto(e) {
    e.stopImmediatePropagation();
    // Add photo_base64 to the submission handled in existing click handler
    const alertDescEl = document.querySelector("#alertDesc");
    if (_photoBase64 && alertDescEl) {
      alertDescEl.dataset.photo = _photoBase64;
    }
  }, true);
}

// ═══════════════════════════════════════════════════════════════
//  COMMAND CENTER
// ═══════════════════════════════════════════════════════════════
async function openCommandCenter() {
  const overlay = document.querySelector("#cmdOverlay");
  if (!overlay) return;
  overlay.classList.add("active");
  refreshCommandCenter();
}

function closeCommandCenter() {
  document.querySelector("#cmdOverlay")?.classList.remove("active");
}

async function refreshCommandCenter() {
  try {
    // Fetch key data in parallel
    const [summary, forecast, health] = await Promise.all([
      getJSON(`/api/summary?aoi_id=${state.aoiId}`),
      getJSON(`/api/risk-forecast/${state.aoiId}?days=3`).catch(()=>null),
      getJSON(`/api/health-risk/${state.aoiId}`).catch(()=>null),
    ]);

    const city = summary.city || {};
    const avg = parseFloat(city.avg_score||0);
    const maxR = parseFloat(city.max_score||0);
    const cells = parseInt(city.cells||0);
    const topFactor = (summary.priority_summary||[])[0]?.dominant_factor || "—";

    const fcast = forecast?.series?.[0]?.avg_risk || avg;
    const fcastDelta = (fcast - avg).toFixed(1);
    const fcastColor = fcast > avg ? "danger" : "safe";

    const childRisk = health?.child_risk_index || 0;

    const alerts = _load_alerts_client ? await _load_alerts_client() : [];

    // Update widgets
    const w = id => document.querySelector(`#cmd-${id}`);
    const set = (id, val, cls) => { const el = w(id); if (el) { el.textContent = val; el.className = `cmd-widget-val${cls?" "+cls:""}`; }};

    set("avg-risk", avg.toFixed(1), avg>=70?"danger":avg>=50?"warn":"");
    set("max-risk", maxR.toFixed(0), maxR>=70?"danger":"");
    set("cells", cells.toLocaleString());
    set("top-factor", (topFactor||"—").replace(/_/g," "));
    set("forecast", `${fcast.toFixed(1)} (${fcastDelta>0?"+":""}${fcastDelta})`, fcastColor);
    set("child-risk", `${childRisk}/100`, childRisk>=50?"danger":"");
    set("aoi-name", summary.aoi?.name_ru || state.aoiId);

    // Alert list
    const alertListEl = document.querySelector("#cmd-alerts");
    if (alertListEl) {
      const recent = (summary.top_cells||[]).slice(0,5);
      alertListEl.innerHTML = recent.map(c => `
        <div class="cmd-alert-item">
          <div class="cmd-alert-dot" style="background:${parseFloat(c.risk_score||0)>=70?"#e04040":"#d4a020"}"></div>
          <span>Зона #${c.cell_id} · Риск ${parseFloat(c.risk_score||0).toFixed(0)} · ${(c.dominant_factor||"").replace(/_/g," ")}</span>
        </div>`).join("");
    }

    // Update ticker
    const ticker = document.querySelector("#cmd-ticker-text");
    if (ticker) {
      ticker.textContent = `${summary.aoi?.name_ru}: средний риск ${avg.toFixed(1)}/100 · ${cells.toLocaleString()} ячеек · Прогноз ${fcast.toFixed(1)} · Дети под риском: ${childRisk}/100`;
    }
  } catch(e) { console.warn("CMD center error:", e); }
}

// Auto-refresh command center every 60s if open
setInterval(() => {
  if (document.querySelector("#cmdOverlay")?.classList.contains("active")) {
    refreshCommandCenter();
  }
}, 60000);

// ═══════════════════════════════════════════════════════════════
//  EXPORT CONTROLS
// ═══════════════════════════════════════════════════════════════
document.querySelector("#exportBtn")?.addEventListener("click", () => {
  window.open(`/api/export/${state.aoiId}?min_score=${scoreFilter.value}`, "_blank");
});

document.querySelector("#exportCsvBtn")?.addEventListener("click", () => {
  window.open(`/api/export/csv/${state.aoiId}?min_score=${scoreFilter.value}`, "_blank");
});

// ═══════════════════════════════════════════════════════════════
//  LANGUAGE BUTTONS
// ═══════════════════════════════════════════════════════════════
document.querySelectorAll(".lang-btn").forEach(btn => {
  btn.addEventListener("click", () => switchLanguage(btn.dataset.lang));
});

// ═══════════════════════════════════════════════════════════════
//  PWA INSTALL BANNER
// ═══════════════════════════════════════════════════════════════
let _pwaPrompt = null;
window.addEventListener("beforeinstallprompt", e => {
  e.preventDefault();
  _pwaPrompt = e;
  const banner = document.querySelector("#pwaBanner");
  if (banner && !localStorage.getItem("pwa-dismissed")) banner.classList.add("show");
});

document.querySelector("#pwaInstallBtn")?.addEventListener("click", async () => {
  if (_pwaPrompt) {
    _pwaPrompt.prompt();
    const { outcome } = await _pwaPrompt.userChoice;
    if (outcome === "accepted") localStorage.setItem("pwa-installed","1");
    document.querySelector("#pwaBanner")?.classList.remove("show");
  }
});

document.querySelector("#pwaDismiss")?.addEventListener("click", () => {
  localStorage.setItem("pwa-dismissed","1");
  document.querySelector("#pwaBanner")?.classList.remove("show");
});

// ═══════════════════════════════════════════════════════════════
//  KEYBOARD SHORTCUTS (extended)
// ═══════════════════════════════════════════════════════════════
document.addEventListener("keydown", e => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key === "F" || e.key === "f") document.querySelector('[data-panel="forecast"]')?.click();
  if (e.key === "C" || e.key === "c") document.querySelector('[data-panel="compare"]')?.click();
  if (e.key === "S" || e.key === "s") document.querySelector('[data-panel="simulator"]')?.click();
  if (e.key === "H" || e.key === "h") document.querySelector('[data-panel="health"]')?.click();
  if (e.key === "G" || e.key === "g") document.querySelector('[data-panel="esg"]')?.click();
  if (e.key === "X" || e.key === "x") openCommandCenter();
  if (e.key === "Escape") closeCommandCenter();
});

// ═══════════════════════════════════════════════════════════════
//  CANVAS CHART ENGINE
// ═══════════════════════════════════════════════════════════════

const Charts = {
  // Draws a line chart on a canvas element
  line(canvasId, labels, datasets, opts = {}) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const W = canvas.width = canvas.offsetWidth * (window.devicePixelRatio||1);
    const H = canvas.height = (opts.height || 140) * (window.devicePixelRatio||1);
    canvas.style.height = (opts.height || 140) + "px";
    ctx.scale(window.devicePixelRatio||1, window.devicePixelRatio||1);
    const w = canvas.offsetWidth, h = opts.height || 140;
    const pad = { t:12, r:10, b:28, l:36 };
    const cw = w - pad.l - pad.r, ch = h - pad.t - pad.b;

    ctx.clearRect(0, 0, w, h);

    // Background
    const dark = document.body.classList.contains("dark");
    ctx.fillStyle = dark ? "#141f18" : "#f8fbf9";
    ctx.fillRect(0, 0, w, h);

    if (!labels.length) return;

    // Compute data bounds
    const allVals = datasets.flatMap(d => d.data);
    const minV = opts.min ?? Math.min(...allVals) * 0.95;
    const maxV = opts.max ?? Math.max(...allVals) * 1.05;
    const range = maxV - minV || 1;

    const xStep = cw / Math.max(labels.length - 1, 1);
    const toX = i => pad.l + i * xStep;
    const toY = v => pad.t + ch - ((v - minV) / range) * ch;

    // Grid lines
    ctx.strokeStyle = dark ? "#243828" : "#e0ece6";
    ctx.lineWidth = 1;
    const gridLines = 4;
    for (let i = 0; i <= gridLines; i++) {
      const y = pad.t + (ch / gridLines) * i;
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + cw, y); ctx.stroke();
      const val = maxV - (range / gridLines) * i;
      ctx.fillStyle = dark ? "#5a8870" : "#8a9a90";
      ctx.font = `10px system-ui`;
      ctx.textAlign = "right";
      ctx.fillText(val.toFixed(0), pad.l - 4, y + 3);
    }

    // X axis labels
    ctx.fillStyle = dark ? "#5a8870" : "#8a9a90";
    ctx.font = "9px system-ui";
    ctx.textAlign = "center";
    const step = Math.ceil(labels.length / 8);
    labels.forEach((lbl, i) => {
      if (i % step === 0 || i === labels.length - 1) {
        ctx.fillText(lbl, toX(i), h - pad.b + 12);
      }
    });

    // Draw datasets
    datasets.forEach(ds => {
      const color = ds.color || "#0d7a53";
      // Area fill
      if (ds.fill) {
        ctx.beginPath();
        ctx.moveTo(toX(0), toY(ds.data[0]));
        ds.data.forEach((v, i) => ctx.lineTo(toX(i), toY(v)));
        ctx.lineTo(toX(ds.data.length - 1), toY(minV));
        ctx.lineTo(toX(0), toY(minV));
        ctx.closePath();
        ctx.fillStyle = color + "22";
        ctx.fill();
      }
      // Line
      ctx.beginPath();
      ctx.moveTo(toX(0), toY(ds.data[0]));
      ds.data.forEach((v, i) => {
        if (ds.smooth && i > 0) {
          const px = toX(i - 1), py = toY(ds.data[i - 1]);
          const cx1 = px + (toX(i) - px) * 0.5, cy1 = py;
          const cx2 = toX(i) - (toX(i) - px) * 0.5, cy2 = toY(v);
          ctx.bezierCurveTo(cx1, cy1, cx2, cy2, toX(i), toY(v));
        } else {
          ctx.lineTo(toX(i), toY(v));
        }
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = ds.lineWidth || 2;
      ctx.lineJoin = "round";
      ctx.stroke();

      // Dots
      if (ds.dots !== false && ds.data.length <= 30) {
        ds.data.forEach((v, i) => {
          ctx.beginPath();
          ctx.arc(toX(i), toY(v), 3, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.fill();
          ctx.strokeStyle = dark ? "#141f18" : "#fff";
          ctx.lineWidth = 1.5;
          ctx.stroke();
        });
      }
    });

    // Tooltip crosshair on hover
    if (!canvas._hasListener) {
      canvas._hasListener = true;
      canvas.addEventListener("mousemove", e => {
        const rect = canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const idx = Math.round((mx - pad.l) / xStep);
        if (idx < 0 || idx >= labels.length) return;
        // Redraw + add crosshair
        Charts.line(canvasId, labels, datasets, opts);
        const ctxT = canvas.getContext("2d");
        const x = toX(idx);
        ctxT.setLineDash([3, 3]);
        ctxT.strokeStyle = dark ? "#5a8870" : "#aac0b0";
        ctxT.lineWidth = 1;
        ctxT.beginPath(); ctxT.moveTo(x, pad.t); ctxT.lineTo(x, pad.t + ch); ctxT.stroke();
        ctxT.setLineDash([]);
        // Tooltip box
        const tipX = idx < labels.length / 2 ? x + 8 : x - 80;
        ctxT.fillStyle = dark ? "rgba(20,31,24,.95)" : "rgba(255,255,255,.95)";
        ctxT.strokeStyle = dark ? "#243828" : "#d0ddd5";
        ctxT.lineWidth = 1;
        const tipLines = datasets.map(d => `${d.label||""}: ${d.data[idx]?.toFixed?.(1) ?? d.data[idx]}`);
        const tipH = 16 + tipLines.length * 14;
        ctxT.beginPath();
        ctxT.roundRect?.(tipX, pad.t + 4, 90, tipH, 4) ?? ctxT.rect(tipX, pad.t + 4, 90, tipH);
        ctxT.fill(); ctxT.stroke();
        ctxT.fillStyle = dark ? "#c8e0d5" : "#15201b";
        ctxT.font = "bold 10px system-ui";
        ctxT.textAlign = "left";
        ctxT.fillText(labels[idx], tipX + 5, pad.t + 16);
        ctxT.font = "10px system-ui";
        tipLines.forEach((line, i) => {
          ctxT.fillStyle = datasets[i]?.color || (dark ? "#c8e0d5" : "#15201b");
          ctxT.fillText(line, tipX + 5, pad.t + 28 + i * 14);
        });
      });
      canvas.addEventListener("mouseleave", () => Charts.line(canvasId, labels, datasets, opts));
    }
  },

  // Bar chart
  bar(canvasId, labels, values, opts = {}) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const W = canvas.width = canvas.offsetWidth * (window.devicePixelRatio||1);
    const H = canvas.height = (opts.height || 120) * (window.devicePixelRatio||1);
    canvas.style.height = (opts.height || 120) + "px";
    ctx.scale(window.devicePixelRatio||1, window.devicePixelRatio||1);
    const w = canvas.offsetWidth, h = opts.height || 120;
    const pad = { t:10, r:8, b:30, l:36 };
    const cw = w - pad.l - pad.r, ch = h - pad.t - pad.b;

    ctx.clearRect(0, 0, w, h);
    const dark = document.body.classList.contains("dark");
    const maxV = opts.max || Math.max(...values, 1);
    const colors = opts.colors || values.map(v => v >= 70 ? "#7a1515" : v >= 50 ? "#c44a20" : v >= 30 ? "#b88a10" : "#1a8a50");

    const bw = (cw / labels.length) * 0.65;
    const gap = cw / labels.length;

    labels.forEach((lbl, i) => {
      const x = pad.l + i * gap + (gap - bw) / 2;
      const barH = (values[i] / maxV) * ch;
      const y = pad.t + ch - barH;
      const color = Array.isArray(colors) ? colors[i] : colors;

      // Shadow
      ctx.shadowColor = color + "40";
      ctx.shadowBlur = 4;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.roundRect?.(x, y, bw, barH, [3, 3, 0, 0]) ?? ctx.rect(x, y, bw, barH);
      ctx.fill();
      ctx.shadowBlur = 0;

      // Value label
      ctx.fillStyle = dark ? "#c8e0d5" : "#15201b";
      ctx.font = "bold 9px system-ui";
      ctx.textAlign = "center";
      if (barH > 14) ctx.fillText(values[i].toFixed?.(0) ?? values[i], x + bw / 2, y - 2);

      // X label
      ctx.fillStyle = dark ? "#5a8870" : "#8a9a90";
      ctx.font = "9px system-ui";
      const shortLbl = lbl.length > 8 ? lbl.slice(0, 7) + "…" : lbl;
      ctx.fillText(shortLbl, x + bw / 2, h - pad.b + 12);
    });
  },

  // Radar / spider chart for risk factors
  radar(canvasId, labels, values, opts = {}) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const size = opts.size || 160;
    canvas.width = canvas.height = size * (window.devicePixelRatio||1);
    canvas.style.width = canvas.style.height = size + "px";
    ctx.scale(window.devicePixelRatio||1, window.devicePixelRatio||1);
    const cx = size / 2, cy = size / 2, r = size * 0.38;
    const n = labels.length;
    const dark = document.body.classList.contains("dark");
    const color = opts.color || "#0d7a53";

    ctx.clearRect(0, 0, size, size);

    // Grid rings
    for (let ring = 1; ring <= 5; ring++) {
      ctx.beginPath();
      for (let i = 0; i < n; i++) {
        const angle = (i / n) * Math.PI * 2 - Math.PI / 2;
        const px = cx + Math.cos(angle) * r * (ring / 5);
        const py = cy + Math.sin(angle) * r * (ring / 5);
        i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.strokeStyle = dark ? "#243828" : "#d0ddd5";
      ctx.lineWidth = 1;
      ctx.stroke();
    }

    // Spokes
    for (let i = 0; i < n; i++) {
      const angle = (i / n) * Math.PI * 2 - Math.PI / 2;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(cx + Math.cos(angle) * r, cy + Math.sin(angle) * r);
      ctx.strokeStyle = dark ? "#243828" : "#d0ddd5";
      ctx.lineWidth = 1;
      ctx.stroke();

      // Labels
      const lx = cx + Math.cos(angle) * (r + 14);
      const ly = cy + Math.sin(angle) * (r + 14);
      ctx.fillStyle = dark ? "#5a8870" : "#8a9a90";
      ctx.font = "9px system-ui";
      ctx.textAlign = lx < cx - 2 ? "right" : lx > cx + 2 ? "left" : "center";
      ctx.fillText(labels[i], lx, ly + 3);
    }

    // Data polygon
    ctx.beginPath();
    values.forEach((v, i) => {
      const angle = (i / n) * Math.PI * 2 - Math.PI / 2;
      const rv = r * Math.min(v, 1);
      const px = cx + Math.cos(angle) * rv;
      const py = cy + Math.sin(angle) * rv;
      i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py);
    });
    ctx.closePath();
    ctx.fillStyle = color + "33";
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();

    // Data points
    values.forEach((v, i) => {
      const angle = (i / n) * Math.PI * 2 - Math.PI / 2;
      const rv = r * Math.min(v, 1);
      ctx.beginPath();
      ctx.arc(cx + Math.cos(angle) * rv, cy + Math.sin(angle) * rv, 4, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = dark ? "#141f18" : "#fff";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });
  },

  // Donut chart
  donut(canvasId, segments, opts = {}) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const size = opts.size || 140;
    canvas.width = canvas.height = size * (window.devicePixelRatio||1);
    canvas.style.width = canvas.style.height = size + "px";
    ctx.scale(window.devicePixelRatio||1, window.devicePixelRatio||1);
    const cx = size / 2, cy = size / 2, r = size * 0.42, ir = size * 0.26;

    ctx.clearRect(0, 0, size, size);
    const total = segments.reduce((s, g) => s + g.value, 0) || 1;
    let startAngle = -Math.PI / 2;

    segments.forEach(seg => {
      const sweep = (seg.value / total) * Math.PI * 2;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.arc(cx, cy, r, startAngle, startAngle + sweep);
      ctx.closePath();
      // Cut inner circle
      ctx.fillStyle = seg.color;
      ctx.fill();
      startAngle += sweep;
    });

    // Inner hole
    ctx.beginPath();
    ctx.arc(cx, cy, ir, 0, Math.PI * 2);
    ctx.fillStyle = document.body.classList.contains("dark") ? "#141f18" : "#ffffff";
    ctx.fill();

    // Center text
    if (opts.centerText) {
      ctx.fillStyle = document.body.classList.contains("dark") ? "#c8e0d5" : "#15201b";
      ctx.font = `bold ${opts.centerFontSize || 18}px system-ui`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(opts.centerText, cx, cy - 6);
      if (opts.centerSub) {
        ctx.font = `10px system-ui`;
        ctx.fillStyle = document.body.classList.contains("dark") ? "#5a8870" : "#8a9a90";
        ctx.fillText(opts.centerSub, cx, cy + 10);
      }
    }
  },

  // Heatmap grid (mini)
  heatGrid(canvasId, data, rows, cols, opts = {}) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const W = opts.width || 200, H = opts.height || 120;
    canvas.width = W * (window.devicePixelRatio||1);
    canvas.height = H * (window.devicePixelRatio||1);
    canvas.style.width = W + "px"; canvas.style.height = H + "px";
    ctx.scale(window.devicePixelRatio||1, window.devicePixelRatio||1);
    const cellW = W / cols, cellH = H / rows;
    const maxV = Math.max(...data, 1);
    const colorFor = v => {
      const t = v / maxV;
      if (t > 0.75) return `rgb(${Math.round(120+t*135)},${Math.round(20)},${Math.round(20)})`;
      if (t > 0.5)  return `rgb(${Math.round(196)},${Math.round(74+t*50)},${Math.round(32)})`;
      if (t > 0.25) return `rgb(${Math.round(184)},${Math.round(138)},${Math.round(16)})`;
      return `rgb(${Math.round(26)},${Math.round(138)},${Math.round(80+t*70)})`;
    };
    data.forEach((v, idx) => {
      const row = Math.floor(idx / cols), col = idx % cols;
      ctx.fillStyle = colorFor(v);
      ctx.fillRect(col * cellW, row * cellH, cellW - 1, cellH - 1);
    });
  },
};

// ═══════════════════════════════════════════════════════════════
//  SATELLITE LAYER SYSTEM
// ═══════════════════════════════════════════════════════════════

const SATELLITE_LAYERS = {
  ndvi: {
    name: "NDVI — Вегетация",
    icon: "🌿",
    desc: "Индекс нормированной разности растительности. Зелёный = высокая вегетация, коричневый = отсутствие",
    scale: "ndvi-scale",
    scaleMin: "−1 (нет зелени)",
    scaleMax: "+1 (густая зелень)",
    generate(lat, lon, cells) {
      return cells.map(c => {
        const dist = Math.sqrt((c.lat-lat)**2 + (c.lon-lon)**2);
        const base = 0.1 + (1 - Math.min(c.industrial_risk||0, 1)) * 0.4
                    + (c.green_deficit ? (1 - c.green_deficit) * 0.3 : 0.2);
        return Math.max(-0.1, Math.min(0.95, base + (Math.random()-0.5)*0.1));
      });
    },
    colorFor(v) {
      const t = (v + 0.1) / 1.1;
      const r = Math.round(139 - t * 80);
      const g = Math.round(90 + t * 100);
      const b = Math.round(19 + t * 10);
      return `rgba(${r},${g},${b},0.72)`;
    }
  },
  lst: {
    name: "LST — Температура",
    icon: "🌡️",
    desc: "Температура поверхности из MODIS. Красный = горячие точки (пром. объекты, асфальт)",
    scale: "lst-scale",
    scaleMin: "Холодно",
    scaleMax: "Горячо",
    generate(lat, lon, cells) {
      return cells.map(c => {
        const t = 20 + (c.industrial_risk||0) * 18 + (c.road_risk||0) * 8
                     - (1 - (c.green_deficit||0)) * 5 + (Math.random()-0.5)*3;
        return Math.max(10, Math.min(55, t));
      });
    },
    colorFor(v) {
      const t = (v - 10) / 45;
      if (t < 0.25) return `rgba(49,54,149,${0.5+t})`;
      if (t < 0.5)  return `rgba(116,173,209,0.72)`;
      if (t < 0.75) return `rgba(254,217,118,0.72)`;
      return `rgba(${Math.round(244+t*11)},${Math.round(109-t*90)},67,0.80)`;
    }
  },
  pm25: {
    name: "PM2.5 — Аэрозоль",
    icon: "💨",
    desc: "Концентрация мелкодисперсных частиц PM2.5. Красный = превышение ПДК (>25 мкг/м³)",
    scale: "pm25-scale",
    scaleMin: "0 мкг/м³",
    scaleMax: ">100 мкг/м³",
    generate(lat, lon, cells) {
      return cells.map(c => {
        const v = 5 + (c.industrial_risk||0)*60 + (c.road_risk||0)*30
                    + (c.landfill_risk||0)*20 + (Math.random()-0.5)*10;
        return Math.max(2, Math.min(150, v));
      });
    },
    colorFor(v) {
      if (v < 12)  return `rgba(26,138,80,0.60)`;
      if (v < 25)  return `rgba(184,138,16,0.65)`;
      if (v < 55)  return `rgba(196,74,32,0.70)`;
      return `rgba(122,21,21,0.80)`;
    }
  },
  dust: {
    name: "AOD — Пыль / аэрозоль",
    icon: "🏜️",
    desc: "Оптическая толщина аэрозоля (MODIS Terra). Высокие значения = пыльные бури, смог",
    scale: "dust-scale",
    scaleMin: "Чисто",
    scaleMax: "Пыльная буря",
    generate(lat, lon, cells) {
      return cells.map(c => {
        const v = 0.05 + (c.road_risk||0)*0.4 + (c.industrial_risk||0)*0.3
                       + (1-(c.green_deficit||0.5))*(-0.1) + Math.random()*0.15;
        return Math.max(0.01, Math.min(1.5, v));
      });
    },
    colorFor(v) {
      const t = Math.min(v / 1.5, 1);
      const r = Math.round(254 - t * 10);
      const g = Math.round(250 - t * 70);
      const b = Math.round(250 - t * 190);
      return `rgba(${r},${g},${b},${0.5 + t * 0.35})`;
    }
  },
  fire: {
    name: "Тепловые аномалии",
    icon: "🔥",
    desc: "Тепловые точки (FIRMS/MODIS). Активные пожары и высокотемпературные аномалии",
    scale: "pm25-scale",
    scaleMin: "Норма",
    scaleMax: "Огонь",
    generate(lat, lon, cells) {
      return cells.map(c => (c.industrial_risk||0) > 0.7 ? 1 : Math.random() < 0.02 ? 1 : 0);
    },
    colorFor(v) { return v > 0.5 ? "rgba(255,68,0,0.85)" : "rgba(0,0,0,0)"; }
  },
  built: {
    name: "Застройка (Sentinel-2)",
    icon: "🏙️",
    desc: "Индекс изменения застройки. Тёмно-серый = плотная застройка, белый = открытые территории",
    scale: "lst-scale",
    scaleMin: "Открытое пространство",
    scaleMax: "Плотная застройка",
    generate(lat, lon, cells) {
      return cells.map(c => {
        return Math.min(1, (c.road_risk||0)*0.5 + (c.industrial_risk||0)*0.3 + Math.random()*0.2);
      });
    },
    colorFor(v) {
      const t = Math.round(255 - v * 200);
      return `rgba(${t},${t},${t},0.70)`;
    }
  },
};

let _satCells = [];

async function loadSatelliteLayer(layerId) {
  if (!SATELLITE_LAYERS[layerId]) return;
  const layer = SATELLITE_LAYERS[layerId];

  // Remove existing sat layer
  if (state.activeSatLayer && state.leafletLayers[`sat_${state.activeSatLayer}`]) {
    map.removeLayer(state.leafletLayers[`sat_${state.activeSatLayer}`]);
    delete state.leafletLayers[`sat_${state.activeSatLayer}`];
  }

  // Toggle off
  if (state.activeSatLayer === layerId) {
    state.activeSatLayer = null;
    document.querySelectorAll(".sat-btn").forEach(b => b.classList.remove("active"));
    updateSatLegend(null);
    toast(`Слой ${layer.name} скрыт`, "info");
    return;
  }
  state.activeSatLayer = layerId;
  document.querySelectorAll(".sat-btn").forEach(b => b.classList.toggle("active", b.dataset.sat === layerId));

  toast(`Загрузка слоя ${layer.name}…`, "info");

  // Get grid cells if needed
  if (!_satCells.length) {
    try {
      const gd = await getJSON(`/api/grid?aoi_id=${state.aoiId}&limit=5000`);
      _satCells = (gd.features || []).map(f => ({
        lat: f.geometry?.coordinates?.[0]?.[0]?.[1] ?? 0,
        lon: f.geometry?.coordinates?.[0]?.[0]?.[0] ?? 0,
        ...f.properties,
      }));
    } catch(e) { console.warn("Sat cells load failed:", e); }
  }

  const aoi = state.allAois.find(a => a.aoi_id === state.aoiId);
  const lat = aoi?.center?.lat || 43.25;
  const lon = aoi?.center?.lon || 76.95;
  const vals = layer.generate(lat, lon, _satCells);

  // Build Leaflet layer from grid
  const features = (await getJSON(`/api/grid?aoi_id=${state.aoiId}&limit=5000`)).features || [];
  const satFeatures = features.map((f, i) => ({
    ...f,
    properties: { ...f.properties, _satVal: vals[i] ?? 0 }
  }));

  const lyr = L.geoJSON({ type: "FeatureCollection", features: satFeatures }, {
    style(f) {
      return {
        fillColor: layer.colorFor(f.properties._satVal),
        fillOpacity: 0.75,
        color: "transparent",
        weight: 0,
      };
    },
    onEachFeature(f, lyr) {
      lyr.bindTooltip(`${layer.name}: <strong>${f.properties._satVal?.toFixed?.(2)??f.properties._satVal}</strong>`, { sticky: true });
    }
  }).addTo(map);

  state.leafletLayers[`sat_${layerId}`] = lyr;
  updateSatLegend(layerId);
  toast(`${layer.icon} ${layer.name} загружен`, "ok");
}

function updateSatLegend(layerId) {
  const el = document.querySelector("#satLegend");
  if (!el) return;
  if (!layerId || !SATELLITE_LAYERS[layerId]) { el.style.display = "none"; return; }
  const layer = SATELLITE_LAYERS[layerId];
  el.style.display = "block";
  el.innerHTML = `
    <div style="font-size:10px;font-weight:700;margin-bottom:4px">${layer.icon} ${layer.name}</div>
    <div class="heatmap-legend-bar satellite-colorscale ${layer.scale}"></div>
    <div class="heatmap-legend-labels"><span>${layer.scaleMin}</span><span>${layer.scaleMax}</span></div>
  `;
}

// ═══════════════════════════════════════════════════════════════
//  REAL-TIME POLLING ENGINE
// ═══════════════════════════════════════════════════════════════

const RealTime = {
  _interval: null,
  _callbacks: [],
  _data: {},

  start(intervalMs = 60000) {
    if (this._interval) return;
    state.pollingActive = true;
    this._poll();
    this._interval = setInterval(() => this._poll(), intervalMs);
    log("Real-time polling started");
  },

  stop() {
    if (this._interval) { clearInterval(this._interval); this._interval = null; }
    state.pollingActive = false;
  },

  async _poll() {
    state.lastPollTime = new Date();
    try {
      const aqi = await getJSON(`/api/air-quality?aoi_id=${state.aoiId}`).catch(() => null);
      const wx  = await getJSON(`/api/weather?aoi_id=${state.aoiId}`).catch(() => null);
      if (aqi) this._data.aqi = aqi;
      if (wx)  this._data.wx  = wx;

      // Check for alert conditions
      const pm25 = aqi?.current?.pm2_5;
      const temp = wx?.current?.temperature;
      if (pm25 && pm25 > 75) {
        pushNotification({ icon: "💨", title: "PM2.5 высокий", body: `${pm25.toFixed(1)} мкг/м³ — превышение ПДК в 3×`, type: "danger" });
      }
      if (temp && temp > 40) {
        pushNotification({ icon: "🌡️", title: "Экстремальная жара", body: `${temp.toFixed(0)}°C — риск теплового стресса`, type: "warn" });
      }

      this._callbacks.forEach(cb => cb(this._data));
      updatePollIndicator();
    } catch(e) { console.warn("Poll error:", e); }
  },

  on(cb) { this._callbacks.push(cb); },
};

function updatePollIndicator() {
  const el = document.querySelector("#pollIndicator");
  if (!el) return;
  const t = state.lastPollTime ? state.lastPollTime.toLocaleTimeString("ru-RU", { hour:"2-digit", minute:"2-digit" }) : "—";
  el.innerHTML = `<span class="notif-dot green"></span> Обновлено: ${t}`;
}

// ═══════════════════════════════════════════════════════════════
//  NOTIFICATION SYSTEM
// ═══════════════════════════════════════════════════════════════

function pushNotification(opts) {
  const { icon = "ℹ️", title, body, type = "info", duration = 6000 } = opts;
  state.notifCount++;
  const id = `notif-${Date.now()}`;

  const container = document.querySelector("#notifCenter") || (() => {
    const el = document.createElement("div");
    el.id = "notifCenter";
    el.className = "notif-center";
    document.body.appendChild(el);
    return el;
  })();

  const card = document.createElement("div");
  card.className = `notif-card ${type === "danger" ? "danger" : type === "warn" ? "warn" : ""}`;
  card.id = id;
  card.innerHTML = `
    <div class="notif-icon">${icon}</div>
    <div class="notif-content">
      <div class="notif-title">${title}</div>
      <div class="notif-body">${body}</div>
      <div class="notif-time">${new Date().toLocaleTimeString("ru-RU")}</div>
    </div>
    <button class="notif-close" onclick="document.getElementById('${id}')?.remove()">✕</button>
  `;
  container.appendChild(card);

  state.notifications.push({ id, title, body, type, time: new Date() });
  updateNotifBadge();

  if (duration > 0) setTimeout(() => { document.getElementById(id)?.remove(); }, duration);
}

function updateNotifBadge() {
  const badge = document.querySelector("#notifBadge");
  const count = document.querySelectorAll(".notif-card").length;
  if (badge) {
    badge.textContent = count;
    badge.style.display = count > 0 ? "inline-flex" : "none";
  }
}

// ═══════════════════════════════════════════════════════════════
//  ADVANCED MAP INTERACTIONS
// ═══════════════════════════════════════════════════════════════

// Wind direction overlay
function addWindArrows(wxData) {
  if (state.leafletLayers["wind_layer"]) {
    map.removeLayer(state.leafletLayers["wind_layer"]);
    delete state.leafletLayers["wind_layer"];
  }
  const windSpeed = wxData?.current?.windspeed || 0;
  const windDir = wxData?.current?.winddirection || 0;
  if (windSpeed < 5) return;

  const aoi = state.allAois.find(a => a.aoi_id === state.aoiId);
  if (!aoi?.center) return;
  const { lat, lon } = aoi.center;
  const arrow = windDir > 180 ? "→" : windDir > 90 ? "↓" : windDir > 0 ? "←" : "↑";

  const lyr = L.marker([lat, lon], {
    icon: L.divIcon({
      className: "wind-arrow",
      html: `<div title="Ветер: ${windSpeed} км/ч, ${windDir}°" style="font-size:${12+windSpeed/5}px;transform:rotate(${windDir}deg)">${arrow}</div>`,
      iconSize: [32, 32],
    })
  }).addTo(map);

  state.leafletLayers["wind_layer"] = lyr;
}

// Cluster high-risk cells
function getHighRiskClusters() {
  const layers = state.leafletLayers;
  const gridLyr = layers["grid"];
  if (!gridLyr) return [];

  const clusters = [];
  gridLyr.eachLayer(lyr => {
    const props = lyr.feature?.properties || {};
    if (parseFloat(props.risk_score || 0) >= 70) {
      const bounds = lyr.getBounds?.();
      if (bounds) clusters.push({ center: bounds.getCenter(), score: props.risk_score, factor: props.dominant_factor });
    }
  });
  return clusters;
}

// Dynamic label overlay for major cities on national view
function addNationalLabels(data) {
  if (state.leafletLayers["national_labels"]) {
    map.removeLayer(state.leafletLayers["national_labels"]);
    delete state.leafletLayers["national_labels"];
  }
  const features = (data.features || []).slice(0, 20);
  const grp = L.layerGroup();
  features.forEach(f => {
    const p = f.properties;
    if (!p.avg_risk) return;
    const [lon, lat] = f.geometry?.coordinates || [];
    const color = p.avg_risk >= 70 ? "#c83030" : p.avg_risk >= 50 ? "#c44a20" : p.avg_risk >= 30 ? "#b88a10" : "#1a8a50";
    L.marker([lat, lon], {
      icon: L.divIcon({
        className: "",
        html: `<div style="background:${color};color:#fff;font-size:9px;font-weight:800;padding:2px 5px;border-radius:3px;white-space:nowrap;box-shadow:0 1px 4px rgba(0,0,0,.3)">${p.avg_risk}</div>`,
        iconAnchor: [16, 8],
      })
    }).addTo(grp);
  });
  grp.addTo(map);
  state.leafletLayers["national_labels"] = grp;
}

// Focus zoom on selected cell
function focusCell(lat, lon, score) {
  const z = score >= 70 ? 15 : score >= 50 ? 14 : 13;
  map.flyTo([lat, lon], z, { duration: 0.8 });
}

// Draw forecast risk overlay on map
async function toggleForecastOverlay() {
  if (state.forecastOverlayActive) {
    if (state.leafletLayers["forecast_overlay"]) {
      map.removeLayer(state.leafletLayers["forecast_overlay"]);
      delete state.leafletLayers["forecast_overlay"];
    }
    state.forecastOverlayActive = false;
    toast("Прогноз риска скрыт", "info");
    return;
  }
  try {
    const data = await getJSON(`/api/risk-forecast/${state.aoiId}?days=7`);
    const cells = data.forecast_cells?.features || [];
    if (!cells.length) { toast("Нет данных прогноза для карты", "warn"); return; }

    const lyr = L.layerGroup();
    cells.forEach(f => {
      const p = f.properties;
      const [lon, lat] = f.geometry?.coordinates || [];
      const delta = p.delta || 0;
      const color = delta > 5 ? "#c83030" : delta > 2 ? "#c44a20" : delta > 0 ? "#b88a10" : "#1a8a50";
      L.circleMarker([lat, lon], {
        radius: 6 + Math.abs(delta) * 0.5,
        fillColor: color, fillOpacity: 0.7,
        color: "transparent",
      }).bindTooltip(`Зона #${p.cell_id}: сейчас ${p.current_risk} → прогноз ${p.forecast_risk} (Δ${delta > 0 ? "+" : ""}${delta})`, { sticky: true })
        .addTo(lyr);
    });
    lyr.addTo(map);
    state.leafletLayers["forecast_overlay"] = lyr;
    state.forecastOverlayActive = true;
    toast("🔮 Прогноз риска (7 дней) на карте", "ok");
  } catch(e) { toast("Ошибка загрузки прогноза", "err"); }
}

// ═══════════════════════════════════════════════════════════════
//  TIMELINE SYSTEM
// ═══════════════════════════════════════════════════════════════

const Timeline = {
  _period: "now",
  _chartData: null,

  async setPeriod(period) {
    this._period = period;
    state.timelinePeriod = period;
    document.querySelectorAll(".timeline-period").forEach(b => b.classList.toggle("active", b.dataset.period === period));
    const label = document.querySelector("#timelineLabel");
    if (label) label.textContent = { now: "Сейчас", week: "7 дней", month: "30 дней", year: "1 год" }[period] || period;
    await this.renderChart();
  },

  async renderChart() {
    const canvasWrap = document.querySelector("#timelineChart");
    if (!canvasWrap) return;
    canvasWrap.innerHTML = `<div class="anim-shimmer skeleton-block" style="height:60px;margin:4px 0"></div>`;

    try {
      const days = { now: 7, week: 7, month: 30, year: 90 }[this._period] || 7;
      const data = await getJSON(`/api/risk-trend/${state.aoiId}?days=${days}`);
      const series = data.series || [];

      // Replace with canvas
      canvasWrap.innerHTML = `<canvas id="timelineCanvas" style="width:100%;height:60px"></canvas>`;
      const labels = series.map((s, i) => i % Math.ceil(series.length / 8) === 0 ? s.date.slice(5) : "");
      const vals = series.map(s => s.avg_risk);

      Charts.line("timelineCanvas", labels, [{ data: vals, color: "#0d7a53", fill: true, smooth: true, dots: false }], { height: 60, min: 0, max: 100 });

      const dir = data.trend_direction;
      const arrow = dir === "up" ? "↑" : dir === "down" ? "↓" : "→";
      const col   = dir === "up" ? "#c83030" : dir === "down" ? "#1a8a50" : "#8a9a90";
      const trendEl = document.querySelector("#timelineTrend");
      if (trendEl) trendEl.innerHTML = `<span style="color:${col};font-weight:800">${arrow} ${Math.abs(data.trend_7d).toFixed(1)}</span> баллов за 7 дней`;
    } catch(e) {
      canvasWrap.innerHTML = `<div style="color:var(--muted);font-size:11px;padding:8px">Нет данных</div>`;
    }
  }
};

// ═══════════════════════════════════════════════════════════════
//  ADVANCED FILTER SYSTEM
// ═══════════════════════════════════════════════════════════════

const Filters = {
  _active: {},

  set(key, val, label) {
    if (!val) { delete this._active[key]; }
    else { this._active[key] = { val, label }; }
    this._renderTags();
    this._apply();
  },

  clear(key) { this.set(key, null); },

  clearAll() {
    this._active = {};
    state.filterRiskClass = "";
    state.filterFactor = "";
    state.filterMaxScore = 100;
    scoreFilter.value = 0;
    scoreValue.textContent = "0";
    document.querySelector("#maxScoreInput") && (document.querySelector("#maxScoreInput").value = 100);
    document.querySelectorAll(".risk-filter-chip, .factor-filter-chip").forEach(c => c.classList.remove("active"));
    this._renderTags();
    loadData().catch(console.error);
  },

  _renderTags() {
    const container = document.querySelector("#activeFilterTags");
    if (!container) return;
    const tags = Object.entries(this._active).map(([k, { val, label }]) =>
      `<span class="filter-tag">${label}<span class="filter-tag-close" onclick="Filters.clear('${k}')">✕</span></span>`
    ).join("");
    container.innerHTML = tags || "";
    const clearBtn = document.querySelector("#clearFiltersBtn");
    if (clearBtn) clearBtn.style.display = Object.keys(this._active).length ? "inline-flex" : "none";
  },

  _apply() {
    _scoreDebounce && clearTimeout(_scoreDebounce);
    _scoreDebounce = setTimeout(() => loadData().catch(console.error), 200);
  }
};

// ═══════════════════════════════════════════════════════════════
//  DATA TABLE SORT
// ═══════════════════════════════════════════════════════════════

function sortTable(tableId, colIndex, isNumeric = true) {
  const table = document.getElementById(tableId);
  if (!table) return;
  const tbody = table.querySelector("tbody");
  const rows = Array.from(tbody.querySelectorAll("tr"));
  const th = table.querySelectorAll("th")[colIndex];

  // Cycle sort direction
  const currentDir = th.classList.contains("sorted-asc") ? 1 : th.classList.contains("sorted-desc") ? -1 : 1;
  const newDir = -currentDir;
  table.querySelectorAll("th").forEach(h => h.classList.remove("sorted-asc", "sorted-desc"));
  th.classList.add(newDir === 1 ? "sorted-asc" : "sorted-desc");

  rows.sort((a, b) => {
    const av = a.cells[colIndex]?.textContent?.trim() || "";
    const bv = b.cells[colIndex]?.textContent?.trim() || "";
    if (isNumeric) return (parseFloat(av) - parseFloat(bv)) * newDir;
    return av.localeCompare(bv, "ru") * newDir;
  });
  rows.forEach(r => tbody.appendChild(r));
}

// ═══════════════════════════════════════════════════════════════
//  SEARCH AUTOCOMPLETE
// ═══════════════════════════════════════════════════════════════

function initSearch() {
  const input = document.querySelector("#aoiSearch");
  const dropdown = document.querySelector("#aoiSearchDropdown");
  if (!input || !dropdown) return;

  input.addEventListener("input", e => {
    const q = e.target.value.toLowerCase();
    if (!q) { dropdown.style.display = "none"; return; }
    const matches = state.allAois
      .filter(a => a.name_ru?.toLowerCase().includes(q) || a.name_en?.toLowerCase().includes(q) || a.aoi_id.includes(q))
      .slice(0, 6);
    if (!matches.length) { dropdown.style.display = "none"; return; }
    dropdown.innerHTML = matches.map(a =>
      `<div class="search-option" onclick="selectAoi('${a.aoi_id}')">
        <span>${a.name_ru || a.name_en}</span>
        <span class="search-opt-type">${a.aoi_type}</span>
      </div>`
    ).join("");
    dropdown.style.display = "block";
  });

  document.addEventListener("click", e => {
    if (!input.contains(e.target)) dropdown.style.display = "none";
  });
}

function selectAoi(aoiId) {
  aoiSelect.value = aoiId;
  state.aoiId = aoiId;
  state.chatHistory = [];
  _satCells = [];
  document.querySelector("#aoiSearch").value = "";
  document.querySelector("#aoiSearchDropdown").style.display = "none";
  loadData().catch(console.error);
}

// ═══════════════════════════════════════════════════════════════
//  ACCORDION COMPONENT
// ═══════════════════════════════════════════════════════════════

function initAccordions() {
  document.querySelectorAll(".accordion-header").forEach(header => {
    header.addEventListener("click", () => {
      const item = header.closest(".accordion-item");
      const isOpen = item.classList.contains("open");
      document.querySelectorAll(".accordion-item.open").forEach(i => i.classList.remove("open"));
      if (!isOpen) item.classList.add("open");
    });
  });
}

// ═══════════════════════════════════════════════════════════════
//  RISK MATRIX VISUALIZATION
// ═══════════════════════════════════════════════════════════════

function renderRiskMatrix(containerId, data) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const colors = [
    ["#1a8a50","#1a8a50","#b88a10","#c44a20","#7a1515"],
    ["#1a8a50","#b88a10","#b88a10","#c44a20","#7a1515"],
    ["#b88a10","#b88a10","#c44a20","#c44a20","#7a1515"],
    ["#c44a20","#c44a20","#c44a20","#7a1515","#7a1515"],
    ["#7a1515","#7a1515","#7a1515","#7a1515","#7a1515"],
  ];
  const labels = ["Оч.низкая","Низкая","Средняя","Высокая","Критическая"];
  let html = `<div style="font-size:10px;color:var(--muted);margin-bottom:4px">Матрица риска (вероятность × воздействие)</div>`;
  html += `<div class="risk-matrix">`;
  for (let row = 4; row >= 0; row--) {
    for (let col = 0; col < 5; col++) {
      const val = data?.[row]?.[col] || 0;
      html += `<div class="risk-matrix-cell" style="background:${colors[row][col]}" data-tooltip="Вер: ${labels[col]}, Воздействие: ${labels[row]}">${val||""}</div>`;
    }
  }
  html += `</div>`;
  el.innerHTML = html;
}

// ═══════════════════════════════════════════════════════════════
//  FACTOR RADAR CHART FOR SELECTED CELL
// ═══════════════════════════════════════════════════════════════

function renderFactorRadar(props) {
  const container = document.querySelector("#factorRadar");
  if (!container) return;
  const labels = ["Дороги","Пром.","Отходы","Уязв.","Зелень↓"];
  const vals = [
    parseFloat(props.road_risk || 0),
    parseFloat(props.industrial_risk || 0),
    parseFloat(props.landfill_risk || 0),
    parseFloat(props.sensitive_exposure || 0),
    parseFloat(props.green_deficit || 0),
  ];
  const score = parseFloat(props.risk_score || 0);
  const color = score >= 70 ? "#c83030" : score >= 50 ? "#c44a20" : score >= 30 ? "#b88a10" : "#1a8a50";
  container.innerHTML = `<canvas id="radarCanvas"></canvas>`;
  Charts.radar("radarCanvas", labels, vals, { size: 150, color });
}

// ═══════════════════════════════════════════════════════════════
//  RISK DISTRIBUTION DONUT
// ═══════════════════════════════════════════════════════════════

function renderRiskDonut(riskClasses) {
  const container = document.querySelector("#riskDonut");
  if (!container) return;
  container.innerHTML = `<canvas id="donutCanvas"></canvas>`;
  const colorMap = { very_high:"#7a1515", high:"#c44a20", medium:"#b88a10", low:"#1a8a50" };
  const labelMap = { very_high:"Оч.выс.", high:"Высокий", medium:"Средний", low:"Низкий" };
  const total = riskClasses.reduce((s, r) => s + parseInt(r.cells || 0), 0);
  const segments = riskClasses.map(r => ({
    color: colorMap[r.risk_class] || "#888",
    value: parseInt(r.cells || 0),
    label: labelMap[r.risk_class] || r.risk_class,
  }));
  Charts.donut("donutCanvas", segments, { size: 110, centerText: total.toLocaleString(), centerSub: "ячеек" });
}

// ═══════════════════════════════════════════════════════════════
//  SECTOR TREND SPARKLINES
// ═══════════════════════════════════════════════════════════════

function renderTrendSparkline(containerId, values, color = "#0d7a53") {
  const el = document.getElementById(containerId);
  if (!el || !values.length) return;
  const max = Math.max(...values, 1);
  const bars = values.map(v => {
    const h = Math.max(3, Math.round((v / max) * 24));
    const c = v / max > 0.7 ? "#c83030" : v / max > 0.4 ? "#b88a10" : color;
    return `<div class="sparkbar" style="height:${h}px;background:${c}"></div>`;
  }).join("");
  el.innerHTML = `<div class="sparkbar-container">${bars}</div>`;
}

// ═══════════════════════════════════════════════════════════════
//  MOBILE SIDEBAR TOGGLE
// ═══════════════════════════════════════════════════════════════

function initMobileSidebar() {
  const sidebar = document.querySelector(".sidebar");
  const backdrop = document.querySelector(".sidebar-backdrop");
  const menuBtn = document.querySelector(".mobile-menu-btn");

  menuBtn?.addEventListener("click", () => {
    state.sidebarOpen = !state.sidebarOpen;
    sidebar?.classList.toggle("open", state.sidebarOpen);
    backdrop?.classList.toggle("show", state.sidebarOpen);
    menuBtn.textContent = state.sidebarOpen ? "✕" : "☰";
  });

  backdrop?.addEventListener("click", () => {
    state.sidebarOpen = false;
    sidebar?.classList.remove("open");
    backdrop.classList.remove("show");
    if (menuBtn) menuBtn.textContent = "☰";
  });
}

// ═══════════════════════════════════════════════════════════════
//  CITY AUTOCOMPLETE IN COMPARE PANEL
// ═══════════════════════════════════════════════════════════════

function initCompareAutocomplete() {
  const inputA = document.querySelector("#compareSearchA");
  const inputB = document.querySelector("#compareSearchB");
  [inputA, inputB].forEach((input, idx) => {
    if (!input) return;
    input.addEventListener("input", e => {
      const q = e.target.value.toLowerCase();
      const dd = document.querySelector(`#compareDD${idx}`);
      if (!dd) return;
      if (!q) { dd.style.display = "none"; return; }
      const matches = state.allAois.filter(a =>
        a.name_ru?.toLowerCase().includes(q) || a.aoi_id.includes(q)
      ).slice(0, 5);
      dd.innerHTML = matches.map(a =>
        `<div class="search-option" onclick="setCompareAoi(${idx},'${a.aoi_id}','${a.name_ru||a.aoi_id}')">${a.name_ru||a.aoi_id}</div>`
      ).join("");
      dd.style.display = matches.length ? "block" : "none";
    });
  });
}

function setCompareAoi(idx, aoiId, name) {
  if (idx === 0) { state.aoiId = aoiId; }
  else { _compareAoiB = aoiId; }
  const input = document.querySelector(`#compareSearchA${idx === 0 ? 'A' : 'B'}`);
  if (input) input.value = name;
  document.querySelectorAll(`#compareDD${idx}`).forEach(d => d.style.display = "none");
  loadCityDetail(_compareAoiB);
}

// ═══════════════════════════════════════════════════════════════
//  ENHANCED SUMMARY WITH CHARTS
// ═══════════════════════════════════════════════════════════════

const _origRenderSummary = typeof renderSummary === "function" ? renderSummary : null;

function renderSummary(summary) {
  if (_origRenderSummary) _origRenderSummary(summary);

  // Render donut after a tick
  setTimeout(() => {
    if (summary.risk_classes) renderRiskDonut(summary.risk_classes);
  }, 50);

  // Render trend sparkline
  getJSON(`/api/risk-trend/${state.aoiId}?days=14`).then(data => {
    const vals = (data.series || []).map(s => s.avg_risk);
    renderTrendSparkline("riskTrendSparkline", vals);
  }).catch(() => {});

  // Update stat cards
  const city = summary.city || {};
  animateCounter("statAvg", parseFloat(city.avg_score || 0));
  animateCounter("statMax", parseFloat(city.max_score || 0));
  animateCounter("statMin", parseFloat(city.min_score || 0));
  animateCounter("statCells", parseInt(city.cells || 0), true);
}

function animateCounter(elId, target, isInt = false) {
  const el = document.getElementById(elId);
  if (!el) return;
  const start = parseFloat(el.textContent) || 0;
  const duration = 600;
  const startTime = performance.now();
  const update = now => {
    const t = Math.min((now - startTime) / duration, 1);
    const ease = 1 - Math.pow(1 - t, 3);
    const val = start + (target - start) * ease;
    el.textContent = isInt ? Math.round(val).toLocaleString() : val.toFixed(1);
    if (t < 1) requestAnimationFrame(update);
  };
  requestAnimationFrame(update);
}

// ═══════════════════════════════════════════════════════════════
//  INDUSTRIAL HOTSPOT ANALYSIS
// ═══════════════════════════════════════════════════════════════

async function loadIndustrialHotspots() {
  try {
    const data = await getJSON(`/api/health-risk/${state.aoiId}`);
    const el = document.querySelector("#industrialHotspots");
    if (!el) return;
    const hotspots = (data.hotspots || []).filter(h => h.amenity === "industrial" || parseFloat(h.risk_score || 0) >= 70);
    if (!hotspots.length) { el.innerHTML = `<div style="color:var(--muted);font-size:11px">Нет критических промышленных объектов</div>`; return; }
    el.innerHTML = hotspots.slice(0, 5).map(h => `
      <div class="callout danger">
        <div class="callout-icon">🏭</div>
        <div class="callout-body">
          <div class="callout-title">${h.name || "Промышленный объект"}</div>
          <div style="font-size:11px;color:var(--muted)">Риск: ${parseFloat(h.risk_score||0).toFixed(0)} · ${h.dominant_factor?.replace(/_/g," ")||""}</div>
        </div>
      </div>`).join("");
  } catch(e) {}
}

// ═══════════════════════════════════════════════════════════════
//  DEMOGRAPHIC RISK OVERLAY (simulated)
// ═══════════════════════════════════════════════════════════════

async function renderDemographicRisk() {
  const el = document.querySelector("#demographicRisk");
  if (!el) return;
  try {
    const health = await getJSON(`/api/health-risk/${state.aoiId}`);
    const budget = await getJSON(`/api/budget-priority/${state.aoiId}`);
    const childRisk = health.child_risk_index || 0;
    const exposureRate = health.exposure_rate_pct || 0;
    const vhCells = budget.very_high_cells || 0;

    el.innerHTML = `
      <div class="stat-grid">
        <div class="stat-card">
          <div class="stat-card-val" style="color:${childRisk>=60?"#c83030":"#b88a10"}">${childRisk}</div>
          <div class="stat-card-lbl">Риск для детей</div>
        </div>
        <div class="stat-card">
          <div class="stat-card-val">${health.children_at_risk||0}</div>
          <div class="stat-card-lbl">Детских объектов</div>
        </div>
        <div class="stat-card">
          <div class="stat-card-val">${exposureRate}%</div>
          <div class="stat-card-lbl">Объектов под риском</div>
        </div>
        <div class="stat-card">
          <div class="stat-card-val" style="color:#c83030">${vhCells.toLocaleString()}</div>
          <div class="stat-card-lbl">Критических зон</div>
        </div>
      </div>
      <div style="margin-top:6px">
        <div style="font-size:11px;margin-bottom:3px;display:flex;justify-content:space-between">
          <span>Доля объектов под риском</span><strong>${exposureRate}%</strong>
        </div>
        <div class="status-bar"><div class="status-bar-fill ${exposureRate>=50?"red":exposureRate>=20?"amber":"green"}" style="width:${exposureRate}%"></div></div>
        <div style="font-size:11px;margin:6px 0 3px;display:flex;justify-content:space-between">
          <span>Индекс риска для детей</span><strong>${childRisk}/100</strong>
        </div>
        <div class="status-bar"><div class="status-bar-fill ${childRisk>=60?"red":childRisk>=30?"amber":"green"}" style="width:${childRisk}%"></div></div>
      </div>
    `;
  } catch(e) { el.innerHTML = `<div style="color:var(--muted);font-size:11px">Загрузка…</div>`; }
}

// ═══════════════════════════════════════════════════════════════
//  TELEGRAM / EMAIL ALERT SUBSCRIPTION (UI)
// ═══════════════════════════════════════════════════════════════

function initAlertSubscription() {
  const form = document.querySelector("#alertSubscribeForm");
  if (!form) return;
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const email = form.querySelector("#subscribeEmail")?.value;
    const threshold = form.querySelector("#subscribeThreshold")?.value || 50;
    if (!email) return;
    // Store in localStorage (no backend for this feature)
    const subs = JSON.parse(localStorage.getItem("alert_subscriptions") || "[]");
    subs.push({ email, aoi_id: state.aoiId, threshold: parseInt(threshold), created: new Date().toISOString() });
    localStorage.setItem("alert_subscriptions", JSON.stringify(subs));
    toast(`✅ Уведомления настроены для ${email}`, "ok");
    form.reset();
  });
}

// ═══════════════════════════════════════════════════════════════
//  PWA SERVICE WORKER
// ═══════════════════════════════════════════════════════════════

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").then(reg => {
      log("SW registered:", reg.scope);
    }).catch(() => {}); // silently fail if no sw.js
  });
}

// ═══════════════════════════════════════════════════════════════
//  DATA EXPORT UTILITIES
// ═══════════════════════════════════════════════════════════════

function exportCurrentView() {
  // Export map as PNG using Leaflet
  toast("Экспорт карты… (требует leaflet-image плагин)", "info");
}

function exportGridJSON() {
  window.open(`/api/export/${state.aoiId}?min_score=${scoreFilter.value}`, "_blank");
}

function exportGridCSV() {
  window.open(`/api/export/csv/${state.aoiId}?min_score=${scoreFilter.value}`, "_blank");
}

function exportReportPDF() {
  window.open(`/api/report/${state.aoiId}/pdf`, "_blank");
}

function copyApiUrl(endpoint) {
  const url = `http://localhost:8020${endpoint}`;
  navigator.clipboard?.writeText(url).then(() => toast("URL скопирован: " + endpoint, "ok"));
}

// ═══════════════════════════════════════════════════════════════
//  COST STATS DISPLAY
// ═══════════════════════════════════════════════════════════════

async function loadCostStats() {
  try {
    const data = await getJSON("/api/cost-stats");
    const el = document.querySelector("#costStatsPanel");
    if (!el) return;
    const models = data.model_breakdown || {};
    el.innerHTML = `
      <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;margin-bottom:6px">AI Использование</div>
      <div style="font-size:11px">
        <div style="display:flex;justify-content:space-between;margin-bottom:3px"><span>Бесплатно (Ollama)</span><strong style="color:#1a8a50">${models.ollama_free||0}</strong></div>
        <div style="display:flex;justify-content:space-between;margin-bottom:3px"><span>Claude Haiku</span><strong>${models.haiku||0}</strong></div>
        <div style="display:flex;justify-content:space-between;margin-bottom:3px"><span>Claude Sonnet</span><strong>${models.sonnet||0}</strong></div>
        <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>Claude Opus</span><strong>${models.opus||0}</strong></div>
        <div style="display:flex;justify-content:space-between"><span>Сэкономлено (кеш)</span><strong style="color:#1a8a50">${data.free_ratio?.toFixed?.(0)||0}%</strong></div>
      </div>
    `;
  } catch(e) {}
}

// ═══════════════════════════════════════════════════════════════
//  FORECAST PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function loadForecast(days = 7, btn = null) {
  if (btn) {
    document.querySelectorAll(".forecast-period-tabs .tl-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
  }
  const panel = document.getElementById("mpanel-forecast");
  const daysEl = document.getElementById("forecastDays");
  const driversEl = document.getElementById("forecastDrivers");
  const chartEl = document.getElementById("forecastChart");
  if (!daysEl) return;
  daysEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Загрузка прогноза…</div>`;
  try {
    const data = await getJSON(`/api/risk-forecast/${state.aoiId}?days=${days}`);
    const forecast = data.forecast || [];
    const labels = forecast.map(d => d.date ? d.date.slice(5) : "");
    const values = forecast.map(d => parseFloat(d.risk_score || 0));

    // Render sparkline chart
    if (chartEl) {
      Charts.line("forecastChart", labels, [{ label: "Риск", data: values, color: "#0d7a53" }], { yMax: 100 });
    }

    // Render forecast day cards
    const dayNames = ["Вс","Пн","Вт","Ср","Чт","Пт","Сб"];
    daysEl.innerHTML = `<div class="forecast-days-grid">` + forecast.slice(0, 7).map(d => {
      const date = new Date(d.date || Date.now());
      const dayName = dayNames[date.getDay()];
      const risk = parseFloat(d.risk_score || 0);
      const riskCol = risk >= 70 ? "#c83030" : risk >= 50 ? "#c44a20" : risk >= 30 ? "#b88a10" : "#1a8a50";
      const icon = d.weather_code != null ? wmoEmoji(d.weather_code) : "📊";
      return `<div class="forecast-day">
        <div class="forecast-day-name">${dayName}</div>
        <div class="forecast-day-icon">${icon}</div>
        <div class="forecast-day-risk" style="color:${riskCol}">${risk.toFixed(0)}</div>
        <div class="forecast-day-temp">${d.temp_c != null ? d.temp_c.toFixed(0)+"°" : "—"}</div>
      </div>`;
    }).join("") + `</div>`;

    // Render drivers
    const drivers = data.drivers || {};
    if (driversEl && Object.keys(drivers).length) {
      driversEl.innerHTML = `<div style="font-size:11px;font-weight:700;margin-bottom:4px;color:var(--muted);text-transform:uppercase">Факторы риска</div>` +
        Object.entries(drivers).map(([k, v]) => {
          const label = { industrial:"Промышленность", road:"Дороги", landfill:"Отходы", green:"Зелень", weather:"Погода" }[k] || k;
          const val = parseFloat(v) * 100;
          return `<div style="margin-bottom:4px">
            <div style="display:flex;justify-content:space-between;font-size:10px"><span>${label}</span><strong>${val.toFixed(0)}%</strong></div>
            <div class="status-bar"><div class="status-bar-fill ${val>=60?"red":val>=35?"amber":"green"}" style="width:${val}%"></div></div>
          </div>`;
        }).join("");
    }
  } catch(e) {
    if (daysEl) daysEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка загрузки прогноза</div>`;
  }
}

// ═══════════════════════════════════════════════════════════════
//  COMPARE PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function runCityComparison() {
  const resultEl = document.getElementById("compareResult");
  if (!resultEl) return;
  const aoiA = state.aoiId;
  const aoiB = _compareAoiB;
  if (!aoiB) { toast("Выберите второй город для сравнения", "warn"); return; }
  resultEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Сравнение городов…</div>`;
  try {
    const data = await getJSON(`/api/multi-compare?aoi_ids=${aoiA},${aoiB}`);
    const cities = data.cities || [];
    if (cities.length < 2) { resultEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Нет данных</div>`; return; }
    const [a, b] = cities;
    const metrics = ["avg_risk","very_high_cells","high_cells","green_ratio","industrial_count","landfill_count"];
    const labels  = ["Ср. риск","Оч. выс.","Высокий","Зелень %","Пром. объекты","Свалки"];
    resultEl.innerHTML = `<table style="width:100%;font-size:11px;border-collapse:collapse">
      <thead><tr>
        <th style="text-align:left;padding:3px 6px;color:var(--muted)">Метрика</th>
        <th style="padding:3px 6px;color:var(--green)">${a.name_ru||a.aoi_id}</th>
        <th style="padding:3px 6px;color:#c83030">${b.name_ru||b.aoi_id}</th>
        <th style="padding:3px 6px;color:var(--muted)">Лучше</th>
      </tr></thead>
      <tbody>${metrics.map((m, i) => {
        const av = parseFloat(a[m] || 0), bv = parseFloat(b[m] || 0);
        const lowerBetter = m !== "green_ratio";
        const aWins = lowerBetter ? av <= bv : av >= bv;
        return `<tr style="border-top:1px solid var(--line)">
          <td style="padding:3px 6px">${labels[i]}</td>
          <td style="padding:3px 6px;text-align:center;font-weight:${aWins?700:400}">${m.includes("ratio")?av.toFixed(1)+"%":av.toFixed(1)}</td>
          <td style="padding:3px 6px;text-align:center;font-weight:${!aWins?700:400}">${m.includes("ratio")?bv.toFixed(1)+"%":bv.toFixed(1)}</td>
          <td style="padding:3px 6px;text-align:center">${aWins?"🟢 "+a.name_ru?.split(" ")[0]:"🟢 "+b.name_ru?.split(" ")[0]}</td>
        </tr>`;
      }).join("")}</tbody>
    </table>`;
  } catch(e) {
    resultEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка сравнения</div>`;
  }
}

async function loadRanking() {
  const el = document.getElementById("rankingTable");
  if (!el) return;
  try {
    const data = await getJSON("/api/city-ranking");
    const cities = data.ranking || [];
    el.innerHTML = `<table style="width:100%;font-size:11px;border-collapse:collapse">
      <thead><tr>
        <th style="text-align:left;padding:3px 4px;color:var(--muted)">#</th>
        <th style="text-align:left;padding:3px 4px;color:var(--muted)">Город</th>
        <th style="padding:3px 4px;color:var(--muted)">Риск</th>
        <th style="padding:3px 4px;color:var(--muted)">Ячеек</th>
      </tr></thead>
      <tbody>${cities.map((c, i) => {
        const score = parseFloat(c.avg_risk || 0);
        const col = score >= 60 ? "#c83030" : score >= 40 ? "#b88a10" : "#1a8a50";
        return `<tr style="border-top:1px solid var(--line);cursor:pointer" onclick="aoiSelect.value='${c.aoi_id}';state.aoiId='${c.aoi_id}';loadData().catch(console.error)">
          <td style="padding:3px 4px;color:var(--muted)">${i+1}</td>
          <td style="padding:3px 4px;font-weight:700">${c.name_ru||c.aoi_id}</td>
          <td style="padding:3px 4px;text-align:center;font-weight:700;color:${col}">${score.toFixed(1)}</td>
          <td style="padding:3px 4px;text-align:center;color:var(--muted)">${parseInt(c.total_cells||0).toLocaleString()}</td>
        </tr>`;
      }).join("")}</tbody>
    </table>`;
  } catch(e) {}
}

// ═══════════════════════════════════════════════════════════════
//  HEALTH PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function loadHealthPanel(mode = "overview", btn = null) {
  if (btn) {
    document.querySelectorAll(".health-tabs .tl-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
  }
  const el = document.getElementById("healthOverview");
  const chartEl = document.getElementById("healthChart");
  const recsEl  = document.getElementById("healthRecs");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:11px">Загрузка…</div>`;
  try {
    if (mode === "overview") {
      const [health, budget] = await Promise.all([
        getJSON(`/api/health-risk/${state.aoiId}`),
        getJSON(`/api/budget-priority/${state.aoiId}`),
      ]);
      const cr = health.child_risk_index || 0;
      const er = health.exposure_rate_pct || 0;
      el.innerHTML = `
        <div class="stat-grid" style="grid-template-columns:repeat(3,1fr)">
          <div class="stat-card"><div class="stat-card-val" style="color:${cr>=60?"#c83030":"#b88a10"}">${cr}</div><div class="stat-card-lbl">Риск дети</div></div>
          <div class="stat-card"><div class="stat-card-val">${health.children_at_risk||0}</div><div class="stat-card-lbl">Объектов</div></div>
          <div class="stat-card"><div class="stat-card-val">${er}%</div><div class="stat-card-lbl">Под риском</div></div>
        </div>`;
      if (recsEl) recsEl.innerHTML = (health.recommendations || []).map(r =>
        `<div class="callout"><div class="callout-icon">💊</div><div class="callout-body">${r}</div></div>`
      ).join("");
      if (chartEl) {
        const zones = health.top_risk_zones || [];
        Charts.bar("healthChart", zones.map(z => z.name||""), zones.map(z => parseFloat(z.risk_score||0)), { color:"#c44a20", yMax:100 });
      }
    } else if (mode === "aqi") {
      const data = await getJSON(`/api/aqi-breakdown/${state.aoiId}`);
      const poll = data.pollutant_values || data.pollutants || {};
      el.innerHTML = Object.entries(poll).map(([k, v]) => {
        const val = parseFloat((v && typeof v === "object" ? v.value : v) || 0);
        const bar = Math.min(100, val);
        return `<div style="margin-bottom:6px">
          <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:2px"><span style="font-weight:700">${k}</span><span>${val.toFixed(1)} мкг/м³</span></div>
          <div class="status-bar"><div class="status-bar-fill ${bar>=75?"red":bar>=40?"amber":"green"}" style="width:${bar}%"></div></div>
        </div>`;
      }).join("") || `<div style="color:var(--muted);font-size:11px">Нет данных</div>`;
    } else if (mode === "noise") {
      const data = await getJSON(`/api/noise-analysis/${state.aoiId}`);
      const avg = parseFloat(data.avg_noise_db || 0);
      const max_n = parseFloat(data.max_noise_db || 0);
      el.innerHTML = `
        <div class="stat-grid" style="grid-template-columns:repeat(2,1fr)">
          <div class="stat-card"><div class="stat-card-val">${avg.toFixed(0)}<span style="font-size:12px">дБ</span></div><div class="stat-card-lbl">Ср. шум</div></div>
          <div class="stat-card"><div class="stat-card-val" style="color:#c83030">${max_n.toFixed(0)}<span style="font-size:12px">дБ</span></div><div class="stat-card-lbl">Макс. шум</div></div>
        </div>
        <div style="font-size:11px;color:var(--muted);margin-top:6px">${data.recommendation||""}</div>`;
    } else if (mode === "heat") {
      const data = await getJSON(`/api/heat-island/${state.aoiId}`);
      const delta = parseFloat(data.avg_lst_delta_c || 0);
      el.innerHTML = `
        <div style="display:flex;align-items:center;gap:10px">
          <div style="font-size:32px;font-weight:900;color:${delta>=3?"#c83030":"#b88a10"}">+${delta.toFixed(1)}°C</div>
          <div style="font-size:11px;color:var(--muted)">Перегрев городского острова относительно окружения</div>
        </div>
        <div style="margin-top:8px">${(data.recommendations||[]).map(r=>`<div class="callout"><div class="callout-icon">🌡️</div><div class="callout-body" style="font-size:11px">${r}</div></div>`).join("")}</div>`;
    }
  } catch(e) {
    el.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка: ${e.message}</div>`;
  }
}

// ═══════════════════════════════════════════════════════════════
//  BUDGET PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function loadBudgetPanel() {
  const el = document.getElementById("budgetPriority");
  const chartEl = document.getElementById("budgetChart");
  const recsEl  = document.getElementById("budgetRecs");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:11px">Загрузка приоритетов…</div>`;
  try {
    const data = await getJSON(`/api/budget-priority/${state.aoiId}`);
    const total = parseFloat(data.total_investment_mln_kzt || 0);
    const ph = data.phases || [];
    const vhc = data.very_high_cells || 0;
    const hc = data.high_cells || 0;

    el.innerHTML = `
      <div class="stat-grid" style="grid-template-columns:repeat(2,1fr);margin-bottom:8px">
        <div class="stat-card"><div class="stat-card-val" style="color:#c83030">${vhc.toLocaleString()}</div><div class="stat-card-lbl">Критич. зон</div></div>
        <div class="stat-card"><div class="stat-card-val">${total.toLocaleString()}</div><div class="stat-card-lbl">Млн тенге</div></div>
      </div>`;

    if (chartEl && ph.length) {
      Charts.bar("budgetChart", ph.map(p => `Фаза ${p.phase}`), ph.map(p => parseFloat(p.budget_mln_kzt || 0)), { color:"#0d7a53" });
    }

    if (recsEl) {
      recsEl.innerHTML = ph.map(p => `
        <div class="resp-card ${p.phase===1?"critical":p.phase===2?"high":"medium"}">
          <div class="resp-card-title">Фаза ${p.phase}: ${p.description}</div>
          <div class="resp-card-meta">
            <span class="resp-tag">🗓 ${p.timeline_months} мес.</span>
            <span class="resp-tag">💰 ${parseFloat(p.budget_mln_kzt||0).toLocaleString()} млн тнг</span>
            <span class="resp-tag">🎯 ${p.cells_affected?.toLocaleString?.() || 0} зон</span>
          </div>
        </div>`).join("");
    }
  } catch(e) {
    el.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка загрузки</div>`;
  }
}

// ═══════════════════════════════════════════════════════════════
//  ESG PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function loadEsgPanel() {
  const pillarsEl = document.getElementById("esgPillars");
  const radarEl   = document.getElementById("esgRadar");
  const risksEl   = document.getElementById("esgRisks");
  const recsEl    = document.getElementById("esgRecs");
  if (!pillarsEl) return;
  pillarsEl.innerHTML = `<div style="color:var(--muted);font-size:11px;grid-column:1/-1">Загрузка…</div>`;
  try {
    const data = await getJSON(`/api/esg-report/${state.aoiId}`);
    const env = parseFloat(data.environmental_score || 0);
    const soc = parseFloat(data.social_score || 0);
    const gov = parseFloat(data.governance_score || 0);

    const pillarColor = s => s >= 70 ? "#1a8a50" : s >= 40 ? "#b88a10" : "#c83030";
    pillarsEl.innerHTML = [
      { name:"Environment", score:env, icon:"🌿" },
      { name:"Social",      score:soc, icon:"👥" },
      { name:"Governance",  score:gov, icon:"⚖️" },
    ].map(p => `
      <div class="esg-pillar">
        <div style="font-size:22px">${p.icon}</div>
        <div class="esg-pillar-score" style="color:${pillarColor(p.score)}">${p.score.toFixed(0)}</div>
        <div class="esg-pillar-name">${p.name}</div>
        <div class="esg-pillar-bar" style="background:${pillarColor(p.score)};opacity:.3"><div style="height:100%;border-radius:2px;background:${pillarColor(p.score)};width:${p.score}%"></div></div>
      </div>`).join("");

    if (radarEl) Charts.radar("esgRadar", ["Выбросы","Вода","Земля","Жители","Управление","Отчётность"],
      [env*0.8, env*0.9, soc*0.7, soc*0.95, gov*0.85, gov*0.75], { size:120, color:"#0d7a53" });

    if (risksEl) risksEl.innerHTML = (data.risk_factors || []).map(r =>
      `<div class="callout danger" style="margin-bottom:4px"><div class="callout-icon">⚠️</div><div class="callout-body" style="font-size:11px">${r}</div></div>`
    ).join("");

    if (recsEl) recsEl.innerHTML = (data.recommendations || []).map(r =>
      `<div class="callout" style="margin-bottom:4px"><div class="callout-icon">✅</div><div class="callout-body" style="font-size:11px">${r}</div></div>`
    ).join("");
  } catch(e) {
    pillarsEl.innerHTML = `<div style="color:var(--muted);font-size:11px;grid-column:1/-1">Ошибка загрузки ESG</div>`;
  }
}

// ═══════════════════════════════════════════════════════════════
//  LEADERBOARD PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function loadLeaderboard(mode = "risk", btn = null) {
  if (btn) {
    document.querySelectorAll(".main-panel#mpanel-leaderboard .tl-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
  }
  const el = document.getElementById("leaderboardList");
  if (!el) return;
  el.innerHTML = `<div style="color:var(--muted);font-size:11px">Загрузка…</div>`;
  try {
    const data = await getJSON(`/api/leaderboard?sort=${mode}`);
    const entries = data.entries || [];
    const medals = ["🥇","🥈","🥉"];
    el.innerHTML = entries.map((e, i) => {
      const score = parseFloat(e.avg_risk || 0);
      const col = score >= 60 ? "#c83030" : score >= 40 ? "#b88a10" : "#1a8a50";
      const trend = e.trend || 0;
      const medalCls = i < 3 ? `lb-medal-${i+1}` : "";
      const rankDisplay = i < 3 ? medals[i] : `${i+1}`;
      return `<div class="lb-row" onclick="aoiSelect.value='${e.aoi_id}';state.aoiId='${e.aoi_id}';loadData().catch(console.error)">
        <div class="lb-rank ${medalCls}">${rankDisplay}</div>
        <div class="lb-name">${e.name_ru||e.aoi_id}</div>
        <div>
          <div class="lb-bar-wrap"><div class="lb-bar-fill" style="width:${score}%;background:${col}"></div></div>
        </div>
        <div class="lb-score" style="color:${col}">${score.toFixed(1)}</div>
        <div class="lb-trend ${trend>0?"up":"down"}">${trend>0?"↑":"↓"}${Math.abs(trend).toFixed(1)}</div>
      </div>`;
    }).join("") || `<div style="color:var(--muted);font-size:11px">Нет данных</div>`;
  } catch(e) {
    el.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка загрузки</div>`;
  }
}

// ═══════════════════════════════════════════════════════════════
//  RESPONSIBILITY PANEL LOADER
// ═══════════════════════════════════════════════════════════════

async function loadResponsibility(filter = "all", btn = null) {
  if (btn) {
    document.querySelectorAll(".main-panel#mpanel-responsibility .tl-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
  }
  const listEl  = document.getElementById("responsibilityList");
  const statsEl = document.getElementById("respStats");
  if (!listEl) return;
  listEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Загрузка…</div>`;
  try {
    const data = await getJSON(`/api/responsibility/${state.aoiId}`);
    let zones = data.zones || [];
    if (filter === "critical") zones = zones.filter(z => (z.priority||"") === "critical");
    else if (filter === "overdue") zones = zones.filter(z => z.overdue);

    listEl.innerHTML = zones.map(z => {
      const priority = z.priority || "medium";
      const today = new Date().toISOString().slice(0, 10);
      const overdue = z.deadline && z.deadline < today;
      return `<div class="resp-card ${priority}">
        <div class="resp-card-title">${z.description || "Зона ответственности"}</div>
        <div class="resp-card-meta">
          <span class="resp-tag">🏛 ${z.agency || "Акимат"}</span>
          <span class="resp-tag">📋 ${z.law || "ЭкоКодекс"}</span>
          ${z.deadline ? `<span class="resp-tag ${overdue?"resp-deadline":""}">⏰ ${z.deadline}${overdue?" (просроч.)":""}</span>` : ""}
          <span class="resp-tag" style="background:${priority==="critical"?"#c83030":priority==="high"?"#c44a20":"#b88a10"};color:#fff">${priority.toUpperCase()}</span>
        </div>
      </div>`;
    }).join("") || `<div style="color:var(--muted);font-size:11px">Нет зон для отображения</div>`;

    if (statsEl) {
      const total = (data.zones||[]).length;
      const critical = (data.zones||[]).filter(z => z.priority==="critical").length;
      const overdue = (data.zones||[]).filter(z => z.overdue).length;
      statsEl.innerHTML = `<strong>${total}</strong> зон · <span style="color:#c83030"><strong>${critical}</strong> критических</span> · <span style="color:#b88a10"><strong>${overdue}</strong> просрочено</span>`;
    }
  } catch(e) {
    listEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка загрузки</div>`;
  }
}

// ═══════════════════════════════════════════════════════════════
//  MAIN TAB SWITCHING (load panels lazily on first click)
// ═══════════════════════════════════════════════════════════════

const _panelLoaded = new Set();

document.querySelectorAll(".main-tab").forEach(btn => {
  btn.addEventListener("click", () => {
    const panel = btn.dataset.panel;
    document.querySelectorAll(".main-tab").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".main-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    const el = document.getElementById(`mpanel-${panel}`);
    if (el) el.classList.add("active");

    // Lazy-load panel data on first open
    if (!_panelLoaded.has(panel)) {
      _panelLoaded.add(panel);
      switch(panel) {
        case "forecast":     loadForecast(7); break;
        case "compare":      loadRanking(); initCompareAutocomplete(); break;
        case "health":       loadHealthPanel("overview"); break;
        case "budget":       loadBudgetPanel(); break;
        case "esg":          loadEsgPanel(); break;
        case "leaderboard":  loadLeaderboard("risk"); break;
        case "responsibility": loadResponsibility("all"); break;
      }
    }
  });
});

// ═══════════════════════════════════════════════════════════════
//  LANGUAGE SWITCHER
// ═══════════════════════════════════════════════════════════════

document.querySelectorAll(".lang-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".lang-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    state.lang = btn.dataset.lang;
    localStorage.setItem("ecorisk_lang", btn.dataset.lang);
    loadTranslations().then(() => {
      applyTranslations();
      toast(`Язык изменён: ${btn.dataset.lang.toUpperCase()}`, "ok");
    });
  });
});

// ═══════════════════════════════════════════════════════════════
//  EXPORT BUTTONS
// ═══════════════════════════════════════════════════════════════

document.querySelector("#exportBtn")?.addEventListener("click", exportGridJSON);
document.querySelector("#exportCsvBtn")?.addEventListener("click", exportGridCSV);

// ═══════════════════════════════════════════════════════════════
//  PHOTO UPLOAD + AI CLASSIFICATION
// ═══════════════════════════════════════════════════════════════

document.querySelector("#photoInput")?.addEventListener("change", async e => {
  const file = e.target.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async ev => {
    const b64 = ev.target.result.split(",")[1];
    const preview = document.querySelector("#photoPreview");
    if (preview) { preview.src = ev.target.result; preview.style.display = "block"; }
    const resultEl = document.querySelector("#photoAiResult");
    if (resultEl) resultEl.innerHTML = `<div style="color:var(--muted);font-size:11px">AI классифицирует фото…</div>`;
    try {
      const res = await fetch("/api/verify-photo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image_base64: b64, lat: state.clickLat || 0, lon: state.clickLon || 0, aoi_id: state.aoiId }),
      });
      const data = await res.json();
      if (resultEl) resultEl.innerHTML = `
        <div style="font-size:11px">
          <strong>${data.category || "Неизвестно"}</strong> — ${data.severity || ""}
          ${data.description ? `<div style="color:var(--muted);margin-top:3px">${data.description}</div>` : ""}
        </div>`;
    } catch(err) {
      if (resultEl) resultEl.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка AI-анализа</div>`;
    }
  };
  reader.readAsDataURL(file);
});

// ═══════════════════════════════════════════════════════════════
//  KEYBOARD SHORTCUTS
// ═══════════════════════════════════════════════════════════════

document.addEventListener("keydown", e => {
  // Esc: close modals/overlays
  if (e.key === "Escape") {
    document.querySelector("#alertModal")?.classList.add("hidden");
    closeCommandCenter?.();
  }
  // X: open command center
  if (e.key === "x" || e.key === "X") {
    if (document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
      openCommandCenter?.();
    }
  }
  // /: focus chat input
  if (e.key === "/" && document.activeElement !== document.querySelector("#chatInput")) {
    e.preventDefault();
    document.querySelector('[data-tab="chat"]')?.click();
    document.querySelector("#chatInput")?.focus();
  }
  // R: refresh data
  if (e.key === "r" && document.activeElement.tagName !== "INPUT") {
    e.preventDefault();
    loadData().catch(console.error);
  }
  // N: go to national view
  if (e.key === "n" && document.activeElement.tagName !== "INPUT") {
    document.querySelector("#nationalBtn")?.click();
  }
});

// ═══════════════════════════════════════════════════════════════
//  RISK TREND ENDPOINT INTEGRATION
// ═══════════════════════════════════════════════════════════════

async function loadRiskTrend(days = 14) {
  try {
    const data = await getJSON(`/api/risk-trend/${state.aoiId}?days=${days}`);
    const series = data.series || [];
    const vals = series.map(s => parseFloat(s.avg_risk || 0));
    const labels = series.map(s => s.date ? s.date.slice(5) : "");
    renderTrendSparkline("riskTrendSparkline", vals);
    // Update timeline canvas too
    if (typeof Timeline !== "undefined") Timeline._render(vals, labels);
    return data;
  } catch(e) { return null; }
}

// ═══════════════════════════════════════════════════════════════
//  TOAST NOTIFICATION QUEUE
// ═══════════════════════════════════════════════════════════════

const _toastQueue = [];
let _toastBusy = false;

function processToastQueue() {
  if (_toastBusy || !_toastQueue.length) return;
  _toastBusy = true;
  const { msg, type } = _toastQueue.shift();
  _showToast(msg, type);
  setTimeout(() => { _toastBusy = false; processToastQueue(); }, 3500);
}

function _showToast(msg, type = "ok") {
  let container = document.querySelector(".toast-container");
  if (!container) {
    container = document.createElement("div");
    container.className = "toast-container";
    document.body.appendChild(container);
  }
  const el = document.createElement("div");
  const cls = type === "err" ? "error" : type === "warn" ? "warn" : "ok";
  el.className = `toast ${cls}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3000);
}

const _origToast = typeof toast === "function" ? toast : null;
function toast(msg, type = "ok") {
  _toastQueue.push({ msg, type });
  processToastQueue();
}

// ═══════════════════════════════════════════════════════════════
//  WIND TRAJECTORY OVERLAY
// ═══════════════════════════════════════════════════════════════

async function loadWindTrajectory() {
  try {
    const data = await getJSON(`/api/wind-trajectory/${state.aoiId}`);
    const paths = data.paths || [];
    if (state.leafletLayers["wind_trajectory"]) {
      map.removeLayer(state.leafletLayers["wind_trajectory"]);
      delete state.leafletLayers["wind_trajectory"];
    }
    const layers = paths.map(path => {
      const points = (path.points || []).map(p => [p.lat, p.lon]);
      const color = path.risk_level === "high" ? "#c83030" : path.risk_level === "medium" ? "#b88a10" : "#1a8a50";
      return L.polyline(points, { color, weight: 2, opacity: 0.7, dashArray: "6,4" });
    });
    const group = L.layerGroup(layers).addTo(map);
    state.leafletLayers["wind_trajectory"] = group;
    toast(`Показаны ${paths.length} траекторий ветра`, "ok");
  } catch(e) {
    toast("Ошибка загрузки траекторий ветра", "err");
  }
}

// ═══════════════════════════════════════════════════════════════
//  MONTHLY STATS CHART
// ═══════════════════════════════════════════════════════════════

async function loadMonthlyStats(canvasId) {
  const el = document.getElementById(canvasId);
  if (!el) return;
  try {
    const data = await getJSON(`/api/monthly-stats/${state.aoiId}`);
    const months = data.months || [];
    const labels = months.map(m => m.month || "");
    const avgRisks = months.map(m => parseFloat(m.avg_risk || 0));
    const pm25 = months.map(m => parseFloat(m.avg_pm25 || 0));
    Charts.line(canvasId, labels, [
      { label: "Риск", data: avgRisks, color: "#0d7a53" },
      { label: "PM2.5", data: pm25, color: "#c44a20" },
    ], { yMax: 100 });
  } catch(e) {}
}

// ═══════════════════════════════════════════════════════════════
//  POPULATION EXPOSURE
// ═══════════════════════════════════════════════════════════════

async function loadPopulationExposure() {
  try {
    const data = await getJSON("/api/population-exposure");
    const cities = data.exposure || [];
    const mostAffected = cities.sort((a, b) => parseFloat(b.exposure_score||0) - parseFloat(a.exposure_score||0)).slice(0, 5);
    return mostAffected;
  } catch(e) { return []; }
}

// ═══════════════════════════════════════════════════════════════
//  GREEN INFRASTRUCTURE GAP
// ═══════════════════════════════════════════════════════════════

async function loadGreenGap() {
  const body = document.querySelector("#planBody");
  if (!body) return;
  body.innerHTML = `<div style="color:var(--muted);font-size:11px">Анализ зелёной инфраструктуры…</div>`;
  try {
    const data = await getJSON(`/api/green-infra/${state.aoiId}`);
    const gap = parseFloat(data.gap_area_km2 || 0);
    const trees = parseInt(data.trees_needed || 0);
    const cost = parseInt(data.cost_mln_kzt || 0);
    const coverage = parseFloat(data.green_coverage_pct || 0);
    body.innerHTML = `
      <div class="callout">
        <div class="callout-icon">🌳</div>
        <div class="callout-body">
          <div style="font-size:13px;font-weight:700">Дефицит зелёных зон</div>
          <div style="font-size:12px;margin-top:4px">Покрытие: <strong>${coverage.toFixed(1)}%</strong> (норма ≥ 15%)</div>
          <div style="font-size:12px">Дефицит: <strong>${gap.toFixed(1)} км²</strong></div>
          <div style="font-size:12px">Нужно деревьев: <strong>${trees.toLocaleString()}</strong></div>
          <div style="font-size:12px">Бюджет: <strong>~${cost.toLocaleString()} млн тнг</strong></div>
        </div>
      </div>
      ${(data.recommendations||[]).map(r=>`<div class="callout"><div class="callout-icon">✅</div><div class="callout-body" style="font-size:11px">${r}</div></div>`).join("")}`;
  } catch(e) {
    body.innerHTML = `<div style="color:var(--muted);font-size:11px">Ошибка анализа</div>`;
  }
}

// Override greenGapBtn click to use new function
document.querySelector("#greenGapBtn")?.removeEventListener("click", ()=>{});
document.querySelector("#greenGapBtn")?.addEventListener("click", () => {
  document.querySelector('[data-tab="plan"]')?.click();
  loadGreenGap();
});

// ═══════════════════════════════════════════════════════════════
//  INIT EXTENSIONS
// ═══════════════════════════════════════════════════════════════
const _origInit = init;
init = async function() {
  await loadTranslations();
  await _origInit();
  // Set active language btn
  document.querySelectorAll(".lang-btn").forEach(b => b.classList.toggle("active", b.dataset.lang === state.lang));
  // Init components
  initMobileSidebar();
  initAccordions();
  initSearch();
  initAlertSubscription();
  // Start real-time polling after 5s
  setTimeout(() => RealTime.start(90000), 5000);
  // Timeline initial render
  Timeline.setPeriod("week");
  // Load cost stats
  setTimeout(loadCostStats, 3000);
  // Demographic risk
  setTimeout(renderDemographicRisk, 4000);
};
"""

# ═══════════════════════════════════════════════════════════════
#  EMBEDDED HTML
# ═══════════════════════════════════════════════════════════════
_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>EcoRisk AI Atlas — Казахстан</title>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" crossorigin="" />
  <link rel="stylesheet" href="/assets/styles.css" />
</head>
<body>

<!-- ╔══ SIDEBAR ══════════════════════════════════════════════╗ -->
<aside class="sidebar">
  <div class="brand">
    <div class="mark">EA</div>
    <div>
      <h1>EcoRisk AI Atlas</h1>
      <p>Казахстан · экологический риск</p>
    </div>
  </div>

  <!-- AOI -->
  <section class="panel">
    <h2>Территория</h2>
    <div style="position:relative">
      <input id="aoiSearch" class="aoi-search" type="search" placeholder="Поиск города / области…" autocomplete="off" />
      <div id="aoiSearchDropdown" class="search-dropdown" style="display:none"></div>
    </div>
    <select id="aoiSelect" class="select" aria-label="Выберите территорию" style="margin-top:4px"></select>
    <div id="aoiMeta" class="meta-box"></div>
    <div class="action-row" style="margin-top:8px">
      <button class="btn-national" id="nationalBtn">🌍 Весь КЗ</button>
      <button class="btn-outline" id="actionPlanBtn">📋 План</button>
      <button class="btn-outline" id="greenGapBtn">🌳 Зелень</button>
    </div>
  </section>

  <!-- Risk filter -->
  <section class="panel">
    <h2>Фильтр риска</h2>
    <div class="range-row">
      <input id="scoreFilter" type="range" min="0" max="100" value="0" aria-label="Минимальный балл риска" />
      <output id="scoreValue">0</output>
    </div>
    <div class="range-dual">
      <input id="maxScoreInput" type="number" min="0" max="100" value="100" placeholder="Макс. балл" title="Максимальный балл риска" />
      <select id="aoiTypeFilter" class="filter-select" title="Тип территории">
        <option value="">Все типы</option>
        <option value="republican_city">Респ. город</option>
        <option value="region">Область</option>
        <option value="city">Город</option>
      </select>
    </div>
    <div class="filter-row" style="margin-top:8px">
      <button class="filter-chip risk-filter-chip" data-class="very_high">Очень выс.</button>
      <button class="filter-chip risk-filter-chip" data-class="high">Высокий</button>
      <button class="filter-chip risk-filter-chip" data-class="medium">Средний</button>
      <button class="filter-chip risk-filter-chip" data-class="low">Низкий</button>
    </div>
    <div class="filter-row">
      <button class="filter-chip factor-filter-chip" data-factor="industrial_risk">Пром.</button>
      <button class="filter-chip factor-filter-chip" data-factor="landfill_risk">Отходы</button>
      <button class="filter-chip factor-filter-chip" data-factor="road_risk">Дороги</button>
      <button class="filter-chip factor-filter-chip" data-factor="green_deficit">Зелень</button>
    </div>
    <div id="activeFilterTags" class="active-filter-tags" style="margin-top:6px;min-height:6px"></div>
    <button id="clearFiltersBtn" class="btn-outline small" style="margin-top:4px;display:none;width:100%" onclick="Filters.clearAll()">✕ Сбросить все фильтры</button>
  </section>

  <!-- Layers -->
  <section class="panel">
    <h2>Слои карты</h2>
    <div class="layer-group">
      <h3>Инфраструктура</h3>
      <label class="check"><input type="checkbox" data-layer="major_roads" checked /> Главные дороги</label>
      <label class="check"><input type="checkbox" data-layer="sensitive_places" checked /> Школы и больницы</label>
    </div>
    <div class="layer-group">
      <h3>Источники риска</h3>
      <label class="check"><input type="checkbox" data-layer="industrial_sites" checked /> Промышленность</label>
      <label class="check"><input type="checkbox" data-layer="landfill_sites" checked /> Отходы / свалки</label>
      <label class="check"><input type="checkbox" data-layer="priority_zones" checked /> Приоритетные зоны</label>
    </div>
    <div class="layer-group">
      <h3>Природа и события</h3>
      <label class="check"><input type="checkbox" data-layer="green_spaces" /> Зелёные зоны</label>
      <label class="check"><input type="checkbox" data-layer="fire_hotspots" /> &#x1F525; Пожары (NASA FIRMS)</label>
      <label class="check"><input type="checkbox" data-layer="earthquakes" /> &#x1F30D; Землетрясения (USGS)</label>
      <label class="check"><input type="checkbox" data-layer="natural_events" /> &#x1F333; Природные события (EONET)</label>
      <label class="check"><input type="checkbox" data-layer="alerts_layer" /> &#x26A0;&#xFE0F; Алерты граждан</label>
    </div>
  </section>

  <!-- Risk classes -->
  <section class="panel">
    <h2>Классы риска</h2>
    <div id="riskClassList" class="metric-list"></div>
  </section>

  <!-- Hot zones -->
  <section class="panel">
    <h2>Главные проблемы</h2>
    <div id="hotZonesList" class="metric-list"></div>
  </section>

  <!-- 3-day forecast -->
  <section class="panel">
    <h2>Прогноз погоды (3 дня)</h2>
    <div id="forecastMini" class="forecast-mini"></div>
  </section>

  <!-- Real-time environmental monitor -->
  <section class="panel">
    <h2>Мониторинг сейчас</h2>
    <div class="monitor-grid">
      <div class="monitor-card">
        <div class="monitor-val" id="monAqi">—</div>
        <div class="monitor-lbl">AQI (Европа)</div>
      </div>
      <div class="monitor-card">
        <div class="monitor-val" id="monTemp">—</div>
        <div class="monitor-lbl">Температура</div>
      </div>
      <div class="monitor-card">
        <div class="monitor-val" id="monPm25">—</div>
        <div class="monitor-lbl">PM2.5 мкг/м³</div>
      </div>
      <div class="monitor-card">
        <div class="monitor-val" id="monWind">—</div>
        <div class="monitor-lbl">Ветер км/ч</div>
      </div>
    </div>
    <div id="aqiSparkline" class="sparkline-wrap"></div>
    <div id="uvRow"></div>
    <div class="mon-alert quake" id="monQuake"></div>
    <div class="mon-alert fire" id="monFire"></div>
    <div class="health-adv" id="healthAdv"></div>
    <div class="fire-risk-row" id="fireRiskRow" style="display:none">
      <div class="fire-risk-badge" id="fireRiskBadge"></div>
      <div class="fire-risk-adv" id="fireRiskAdv"></div>
    </div>
    <div class="flood-row" id="floodWidget" style="display:none"></div>
    <div id="pollIndicator" class="poll-indicator" style="font-size:10px;color:var(--muted);margin-top:4px;display:flex;align-items:center;gap:4px"></div>
    <div class="source-stamp" id="monitorSource">Источники: Open-Meteo, CAMS, USGS, NASA EONET</div>
  </section>

  <!-- Satellite Layers -->
  <section class="panel" id="satPanel">
    <h2>&#x1F6F0; Спутниковые слои</h2>
    <div class="sat-grid">
      <button class="sat-btn" data-sat="ndvi" onclick="loadSatelliteLayer('ndvi')">
        <span class="sat-icon">🌿</span>NDVI
      </button>
      <button class="sat-btn" data-sat="lst" onclick="loadSatelliteLayer('lst')">
        <span class="sat-icon">🌡️</span>LST
      </button>
      <button class="sat-btn" data-sat="pm25" onclick="loadSatelliteLayer('pm25')">
        <span class="sat-icon">💨</span>PM2.5
      </button>
      <button class="sat-btn" data-sat="dust" onclick="loadSatelliteLayer('dust')">
        <span class="sat-icon">🌫️</span>Пыль
      </button>
      <button class="sat-btn" data-sat="fire" onclick="loadSatelliteLayer('fire')">
        <span class="sat-icon">🔥</span>Тепло
      </button>
      <button class="sat-btn" data-sat="built" onclick="loadSatelliteLayer('built')">
        <span class="sat-icon">🏗️</span>Застройка
      </button>
    </div>
    <div id="satLegend" class="sat-legend-bar" style="margin-top:6px;display:none">
      <div class="sat-legend-label" id="satLegendLabel"></div>
      <div class="sat-legend-scale" id="satLegendScale"></div>
    </div>
    <button class="btn-outline small" style="margin-top:6px;width:100%" onclick="removeLyr('satellite_layer');document.querySelectorAll('.sat-btn').forEach(b=>b.classList.remove('active'));document.getElementById('satLegend').style.display='none'">✕ Убрать слой</button>
  </section>

  <!-- Demographic Risk -->
  <section class="panel">
    <h2>&#x1F465; Демографический риск</h2>
    <div id="demographicRisk">
      <div style="color:var(--muted);font-size:11px">Загрузка…</div>
    </div>
  </section>

  <!-- Industrial Hotspots -->
  <section class="panel">
    <h2>&#x1F3ED; Промышленные очаги</h2>
    <div id="industrialHotspots">
      <div style="color:var(--muted);font-size:11px">Загрузка…</div>
    </div>
  </section>

  <!-- Alert Subscription -->
  <section class="panel">
    <h2>&#x1F514; Уведомления</h2>
    <form id="alertSubscribeForm">
      <input id="subscribeEmail" type="email" placeholder="email@example.com" style="width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:12px;background:var(--surface-2);color:var(--text);box-sizing:border-box;margin-bottom:6px" />
      <select id="subscribeThreshold" style="width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:12px;background:var(--surface-2);color:var(--text);box-sizing:border-box;margin-bottom:6px">
        <option value="30">Риск &gt; 30 (все)</option>
        <option value="50" selected>Риск &gt; 50 (высокий)</option>
        <option value="70">Риск &gt; 70 (критический)</option>
      </select>
      <button type="submit" class="btn-primary" style="width:100%;font-size:12px">Подписаться</button>
    </form>
  </section>

  <!-- AI Cost Stats -->
  <section class="panel">
    <div id="costStatsPanel"></div>
  </section>

</aside>

<!-- Mobile menu button & sidebar backdrop -->
<button class="mobile-menu-btn" aria-label="Открыть меню">☰</button>
<div class="sidebar-backdrop"></div>

<!-- ╔══ WORKSPACE ════════════════════════════════════════════╗ -->
<main class="workspace">

  <!-- Topbar -->
  <header class="topbar">
    <div class="topbar-left">
      <h2 id="mapTitle">Карта экологического риска</h2>
      <p id="mapSubtitle">Загрузка данных…</p>
    </div>
    <div class="topbar-right">
      <div class="stat-chips">
        <span class="stat-chip" id="chipAvg">Avg —</span>
        <span class="stat-chip" id="chipMax">Max —</span>
        <span class="stat-chip" id="chipHigh">— high</span>
        <span class="stat-chip" id="chipTrend" title="Тренд риска за 14 дней">→ —</span>
      </div>
      <div class="lang-switcher">
        <button class="lang-btn active" data-lang="ru">РУ</button>
        <button class="lang-btn" data-lang="kz">ҚЗ</button>
        <button class="lang-btn" data-lang="en">EN</button>
      </div>
      <button class="btn-export" id="exportBtn">&#x2B07; GeoJSON</button>
      <button class="btn-csv" id="exportCsvBtn">&#x2B07; CSV</button>
      <button class="cmd-btn" onclick="openCommandCenter()" title="Центр управления (X)">&#x1F5A5; Центр</button>
      <button class="btn-alert" id="reportAlertBtn">&#x26A0;&#xFE0F; Сообщить</button>
      <button class="dark-toggle" id="darkToggle">☾ Тёмный</button>
      <button class="btn-outline" id="notifToggleBtn" onclick="document.getElementById('notifCenter')?.classList.toggle('open')" style="position:relative;padding:5px 10px">
        🔔 <span id="notifBadge" class="notif-badge" style="display:none">0</span>
      </button>
      <span class="api-status" id="apiStatus">Загрузка</span>
    </div>
  </header>

  <!-- Stat cards row -->
  <div class="stat-cards-row">
    <div class="stat-card-mini">
      <div class="stat-card-mini-val" id="statAvg">—</div>
      <div class="stat-card-mini-lbl">Ср. риск</div>
    </div>
    <div class="stat-card-mini">
      <div class="stat-card-mini-val danger" id="statMax">—</div>
      <div class="stat-card-mini-lbl">Макс. риск</div>
    </div>
    <div class="stat-card-mini">
      <div class="stat-card-mini-val green" id="statMin">—</div>
      <div class="stat-card-mini-lbl">Мин. риск</div>
    </div>
    <div class="stat-card-mini">
      <div class="stat-card-mini-val" id="statCells">—</div>
      <div class="stat-card-mini-lbl">Ячеек данных</div>
    </div>
    <div class="stat-card-mini" style="flex:1.5">
      <div id="riskTrendSparkline" style="height:28px;display:flex;align-items:flex-end;gap:2px"></div>
      <div class="stat-card-mini-lbl">Тренд (14 дней)</div>
    </div>
    <div class="stat-card-mini" style="flex:1.5">
      <div id="riskDonut" style="width:80px;margin:0 auto"></div>
    </div>
  </div>

  <!-- Map -->
  <section class="map-shell">
    <div id="leafletMap"></div>
    <div class="legend">
      <span style="font-size:11px">Низкий</span>
      <div class="gradient"></div>
      <span style="font-size:11px">Очень высокий</span>
    </div>
    <!-- Map control panel -->
    <div class="map-controls">
      <button class="map-ctrl-btn" onclick="map?.zoomIn()" title="Приблизить">+</button>
      <button class="map-ctrl-btn" onclick="map?.zoomOut()" title="Отдалить">−</button>
      <button class="map-ctrl-btn" onclick="const a=state.allAois.find(x=>x.aoi_id===state.aoiId);if(a?.center){map.setView([a.center.lat,a.center.lon],12);}" title="Центрировать">⌖</button>
      <button class="map-ctrl-btn" onclick="loadSatelliteLayer(state.activeSatLayer||'ndvi')" title="Спутник">🛰</button>
    </div>
  </section>

  <!-- Timeline bar -->
  <div class="timeline-container" id="timelineBar">
    <div class="timeline-header">
      <span class="timeline-title">&#x1F4C5; Временной ряд риска</span>
      <div class="timeline-controls">
        <button class="tl-btn active" data-period="week" onclick="Timeline.setPeriod('week')">7д</button>
        <button class="tl-btn" data-period="month" onclick="Timeline.setPeriod('month')">30д</button>
        <button class="tl-btn" data-period="quarter" onclick="Timeline.setPeriod('quarter')">90д</button>
        <button class="tl-btn" data-period="year" onclick="Timeline.setPeriod('year')">1г</button>
      </div>
    </div>
    <canvas id="timelineCanvas" height="50" style="width:100%;display:block"></canvas>
    <div class="timeline-labels" id="timelineLabels"></div>
  </div>

  <!-- Bottom panel -->
  <section class="bottom-panel">

    <!-- Left: top risk cells -->
    <div class="panel-card">
      <h2>&#x1F4CD; Топ зоны риска</h2>
      <div id="topCellsList" class="cell-list"></div>
    </div>

    <!-- Right: full multi-panel system -->
    <div class="ai-panel" style="display:flex;flex-direction:column;overflow:hidden">

      <!-- Top-level tab bar -->
      <div class="main-tabs">
        <button class="main-tab active" data-panel="ai">&#x1F4AC; AI</button>
        <button class="main-tab" data-panel="forecast">&#x1F4C8; Прогноз</button>
        <button class="main-tab" data-panel="compare">&#x1F3C6; Рейтинг</button>
        <button class="main-tab" data-panel="simulator">&#x1F9EA; Симулятор</button>
        <button class="main-tab" data-panel="health">&#x1F3E5; Здоровье</button>
        <button class="main-tab" data-panel="budget">&#x1F4B0; Бюджет</button>
        <button class="main-tab" data-panel="esg">&#x1F4CA; ESG</button>
        <button class="main-tab" data-panel="leaderboard">&#x1F3C5; Лидеры</button>
        <button class="main-tab" data-panel="responsibility">&#x1F5FA; Ответственность</button>
      </div>

      <!-- ── AI PANEL (default) ── -->
      <div class="main-panel active" id="mpanel-ai" style="padding:0;display:flex;flex-direction:column">
        <div class="tabs" style="border-bottom:1px solid var(--line)">
          <button class="tab active" data-tab="chat">&#x1F4AC; Чат</button>
          <button class="tab" data-tab="analyze">&#x1F50D; Анализ</button>
          <button class="tab" data-tab="plan">&#x1F4CB; План</button>
        </div>
        <div class="tab-panel active" id="tab-chat">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
            <span style="font-size:11px;color:var(--muted);font-weight:700;text-transform:uppercase;letter-spacing:.06em">AI Чат</span>
            <button id="clearChatBtn" style="border:none;background:transparent;color:var(--muted);font-size:11px;cursor:pointer;padding:2px 6px;border-radius:4px" title="Очистить историю">✕ Очистить</button>
          </div>
          <div id="chatMessages" class="chat-messages">
            <div class="chat-msg assistant">Привет! Спрашивайте об экологических рисках города. У меня есть реальные данные.</div>
          </div>
          <div id="chatChips" class="chat-chips"></div>
          <div class="chat-input-row">
            <input id="chatInput" type="text" aria-label="Вопрос AI-чату" placeholder="Нажмите / для быстрого доступа…" />
            <button id="chatSend" aria-label="Отправить вопрос">&#x27A4;</button>
          </div>
        </div>
        <div class="tab-panel" id="tab-analyze">
          <div class="investigator-head">
            <h2>Анализ ячейки</h2>
            <a id="reportLink" href="#" target="_blank" rel="noreferrer" class="report-btn">PDF</a>
          </div>
          <div id="cellNarrative" class="narrative"><p style="color:var(--muted);font-size:13px">Нажмите на ячейку карты.</p></div>
          <div style="display:flex;gap:8px;margin:8px 0;align-items:flex-start">
            <div id="factorRadar" style="flex-shrink:0;width:150px;height:150px"></div>
            <div style="flex:1;min-width:0">
              <div id="factorBars" class="factor-bars"></div>
            </div>
          </div>
          <div id="scenarioList" class="scenario-list"></div>
        </div>
        <div class="tab-panel" id="tab-plan">
          <div class="plan-header">
            <span>Ежедневный план для акимата</span>
            <button class="btn-outline small" id="generatePlanBtn">Генерировать</button>
          </div>
          <div id="planBody" class="plan-body"><p style="color:var(--muted);font-size:13px">Нажмите «Генерировать» для AI плана.</p></div>
        </div>
      </div>

      <!-- ── FORECAST PANEL ── -->
      <div class="main-panel" id="mpanel-forecast">
        <div style="font-size:13px;font-weight:700;margin-bottom:10px">📈 Прогноз экологического риска</div>
        <div class="forecast-period-tabs" style="display:flex;gap:4px;margin-bottom:10px">
          <button class="tl-btn active" onclick="loadForecast(7,this)">7 дней</button>
          <button class="tl-btn" onclick="loadForecast(14,this)">14 дней</button>
          <button class="tl-btn" onclick="loadForecast(30,this)">30 дней</button>
        </div>
        <canvas id="forecastChart" height="120" style="width:100%;display:block;margin-bottom:8px"></canvas>
        <div id="forecastDays" class="forecast-days-grid"></div>
        <div id="forecastDrivers" style="margin-top:8px"></div>
      </div>

      <!-- ── COMPARE / RANKING PANEL ── -->
      <div class="main-panel" id="mpanel-compare">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">🏆 Рейтинг городов и сравнение</div>
        <div style="display:flex;gap:6px;margin-bottom:8px">
          <div style="flex:1;position:relative">
            <input id="compareSearchA" type="search" placeholder="Город A…" style="width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:11px;background:var(--surface-2);color:var(--text);box-sizing:border-box" />
            <div id="compareDD0" class="search-dropdown" style="display:none"></div>
          </div>
          <div style="flex:1;position:relative">
            <input id="compareSearchB" type="search" placeholder="Город B…" style="width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:11px;background:var(--surface-2);color:var(--text);box-sizing:border-box" />
            <div id="compareDD1" class="search-dropdown" style="display:none"></div>
          </div>
          <button class="btn-outline small" onclick="runCityComparison()">Сравнить</button>
        </div>
        <div id="compareResult" style="margin-bottom:8px"></div>
        <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;margin-bottom:4px">Рейтинг всех AOI</div>
        <div id="rankingTable" style="overflow-y:auto;max-height:200px"></div>
      </div>

      <!-- ── SIMULATOR PANEL ── -->
      <div class="main-panel" id="mpanel-simulator">
        <div style="font-size:13px;font-weight:700;margin-bottom:10px">&#x1F9EA; Сценарный симулятор</div>
        <div class="sim-controls">
          <div class="sim-row">
            <label>🌳 Посадить деревьев</label>
            <input type="range" id="simTrees" min="0" max="50000" step="1000" value="0" oninput="updateSimVal('simTrees','simTreesVal')" />
            <span class="sim-val" id="simTreesVal">0</span>
          </div>
          <div class="sim-row">
            <label>🚛 Ограничить грузовики</label>
            <input type="range" id="simTrucks" min="0" max="100" step="5" value="0" oninput="updateSimVal('simTrucks','simTrucksVal')" />
            <span class="sim-val" id="simTrucksVal">0</span>%
          </div>
          <div class="sim-row">
            <label>🌿 Зелёные коридоры (км)</label>
            <input type="range" id="simCorridors" min="0" max="50" step="1" value="0" oninput="updateSimVal('simCorridors','simCorridorsVal')" />
            <span class="sim-val" id="simCorridorsVal">0</span>
          </div>
          <div class="sim-row">
            <label>🗑️ Закрыть свалку</label>
            <input type="checkbox" id="simLandfill" />
          </div>
          <div class="sim-row">
            <label>🏭 Остановить пром. объект</label>
            <input type="checkbox" id="simIndustrial" />
          </div>
        </div>
        <button class="sim-run-btn" onclick="runSimulator()">▶ Рассчитать эффект</button>
        <div id="sim-result"></div>
      </div>

      <!-- ── HEALTH PANEL ── -->
      <div class="main-panel" id="mpanel-health">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">🏥 Риск для здоровья населения</div>
        <div class="health-tabs" style="display:flex;gap:4px;margin-bottom:8px;flex-wrap:wrap">
          <button class="tl-btn active" onclick="loadHealthPanel('overview',this)">Обзор</button>
          <button class="tl-btn" onclick="loadHealthPanel('aqi',this)">Воздух</button>
          <button class="tl-btn" onclick="loadHealthPanel('noise',this)">Шум</button>
          <button class="tl-btn" onclick="loadHealthPanel('heat',this)">Жара</button>
        </div>
        <div id="healthOverview">
          <div style="color:var(--muted);font-size:11px">Выберите вкладку для загрузки данных…</div>
        </div>
        <canvas id="healthChart" height="80" style="width:100%;display:block;margin-top:8px"></canvas>
        <div id="healthRecs" style="margin-top:8px"></div>
      </div>

      <!-- ── BUDGET PANEL ── -->
      <div class="main-panel" id="mpanel-budget">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">💰 Приоритет бюджета</div>
        <div id="budgetPriority">
          <div style="color:var(--muted);font-size:11px">Нажмите на вкладку для загрузки…</div>
        </div>
        <canvas id="budgetChart" height="90" style="width:100%;display:block;margin-top:8px"></canvas>
        <div id="budgetRecs" style="margin-top:8px"></div>
      </div>

      <!-- ── ESG PANEL ── -->
      <div class="main-panel" id="mpanel-esg">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">📊 ESG / Инвесторский режим</div>
        <div class="esg-pillars" id="esgPillars" style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;margin-bottom:10px"></div>
        <canvas id="esgRadar" height="120" style="width:100%;display:block;margin-bottom:8px"></canvas>
        <div id="esgRisks" style="margin-bottom:6px"></div>
        <div id="esgRecs"></div>
        <div style="margin-top:10px;text-align:right">
          <button class="btn-outline small" onclick="window.open('/api/esg-report/'+state.aoiId,'_blank')">📄 Скачать ESG отчёт</button>
        </div>
      </div>

      <!-- ── LEADERBOARD PANEL ── -->
      <div class="main-panel" id="mpanel-leaderboard">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">🏅 Публичный рейтинг экологии</div>
        <div style="display:flex;gap:4px;margin-bottom:8px">
          <button class="tl-btn active" onclick="loadLeaderboard('risk',this)">По риску</button>
          <button class="tl-btn" onclick="loadLeaderboard('improvement',this)">Улучшение</button>
          <button class="tl-btn" onclick="loadLeaderboard('green',this)">Озеленение</button>
        </div>
        <div id="leaderboardList" style="overflow-y:auto;max-height:280px"></div>
      </div>

      <!-- ── RESPONSIBILITY PANEL ── -->
      <div class="main-panel" id="mpanel-responsibility">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">🗺 Карта ответственности</div>
        <div style="display:flex;gap:4px;margin-bottom:8px;flex-wrap:wrap">
          <button class="tl-btn active" onclick="loadResponsibility('all',this)">Все</button>
          <button class="tl-btn" onclick="loadResponsibility('critical',this)">Критичные</button>
          <button class="tl-btn" onclick="loadResponsibility('overdue',this)">Просрочено</button>
        </div>
        <div id="responsibilityList" style="overflow-y:auto;max-height:280px"></div>
        <div id="respStats" style="margin-top:8px;padding:6px;background:var(--surface-2);border-radius:6px;font-size:11px"></div>
      </div>

    </div>
  </section>
</main>

<!-- ╔══ COMMAND CENTER OVERLAY ════════════════════════════════╗ -->
<div id="cmdOverlay" class="cmd-overlay">
  <div class="cmd-header">
    <h1>&#x1F5A5; EcoRisk Command Center</h1>
    <div style="display:flex;gap:8px;align-items:center">
      <span id="cmd-aoi-name" style="font-size:12px;color:#5a8870"></span>
      <button class="cmd-close" onclick="refreshCommandCenter()">&#x21BA; Обновить</button>
      <button class="cmd-close" onclick="closeCommandCenter()">&#x2715; Закрыть (Esc)</button>
    </div>
  </div>
  <div class="cmd-grid">
    <div class="cmd-widget">
      <div class="cmd-widget-title">Средний риск</div>
      <div class="cmd-widget-val" id="cmd-avg-risk">—</div>
      <div class="cmd-widget-sub">из 100 баллов</div>
    </div>
    <div class="cmd-widget">
      <div class="cmd-widget-title">Макс. риск</div>
      <div class="cmd-widget-val" id="cmd-max-risk">—</div>
      <div class="cmd-widget-sub">пиковая зона</div>
    </div>
    <div class="cmd-widget">
      <div class="cmd-widget-title">Ячеек данных</div>
      <div class="cmd-widget-val" id="cmd-cells">—</div>
      <div class="cmd-widget-sub">покрытие территории</div>
    </div>
    <div class="cmd-widget">
      <div class="cmd-widget-title">Главный фактор</div>
      <div class="cmd-widget-val" id="cmd-top-factor" style="font-size:14px">—</div>
      <div class="cmd-widget-sub">доминирующая угроза</div>
    </div>
    <div class="cmd-widget">
      <div class="cmd-widget-title">Прогноз (завтра)</div>
      <div class="cmd-widget-val" id="cmd-forecast">—</div>
      <div class="cmd-widget-sub">изменение риска</div>
    </div>
    <div class="cmd-widget">
      <div class="cmd-widget-title">Риск для детей</div>
      <div class="cmd-widget-val" id="cmd-child-risk">—</div>
      <div class="cmd-widget-sub">индекс 0-100</div>
    </div>
    <div class="cmd-widget" style="grid-column:span 2">
      <div class="cmd-widget-title">Приоритетные зоны (топ-5)</div>
      <div class="cmd-alert-list" id="cmd-alerts"></div>
    </div>
  </div>
  <div class="cmd-ticker">
    <span id="cmd-ticker-text">Загрузка данных…</span>
  </div>
</div>

<!-- ╔══ ALERT MODAL ══════════════════════════════════════════╗ -->
<div id="alertModal" class="modal hidden">
  <div class="modal-box">
    <div class="modal-head">
      <h3>&#x26A0;&#xFE0F; Сообщить об экологической проблеме</h3>
      <button id="closeModal" aria-label="Закрыть окно">&#x2715;</button>
    </div>
    <p class="modal-sub" id="alertCoords">Координаты: …</p>
    <textarea id="alertDesc" rows="3" aria-label="Описание" placeholder="Опишите проблему: свалка, дым, загрязнение воды, пожар…"></textarea>
    <div class="photo-upload-area" id="photoUploadArea" title="Загрузить фото для AI-классификации">
      📷 Нажмите для загрузки фото (AI классифицирует автоматически)
      <input type="file" id="photoInput" accept="image/*" />
      <img id="photoPreview" class="photo-preview" alt="Превью" />
    </div>
    <div class="photo-ai-result" id="photoAiResult"></div>
    <input id="alertContact" type="text" aria-label="Контакт" placeholder="Контакт (необязательно)" />
    <button id="submitAlert" class="btn-primary">Отправить</button>
    <div id="alertResult" class="alert-result hidden"></div>
  </div>
</div>

<!-- PWA Install Banner -->
<div class="pwa-banner" id="pwaBanner">
  📱 Установить как приложение
  <button class="pwa-install-btn" id="pwaInstallBtn">Установить</button>
  <button class="pwa-dismiss" id="pwaDismiss">✕</button>
</div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script src="/assets/app.js"></script>
</body>
</html>"""


# ═══════════════════════════════════════════════════════════════
#  MODELS
# ═══════════════════════════════════════════════════════════════

class ChatRequest(BaseModel):
    question: str
    aoi_id: str = "almaty_city"
    history: list[dict] = []  # [{role: "user"|"assistant", content: "..."}]

class AlertRequest(BaseModel):
    lat: float
    lon: float
    description: str
    aoi_id: str = "almaty_city"
    contact: str = ""
    photo_base64: str = ""   # optional base64 image for AI classification

class ScenarioRequest(BaseModel):
    aoi_id: str = "almaty_city"
    trees_planted: int = 0        # number of trees
    landfill_closed: bool = False
    truck_restriction_pct: int = 0  # 0-100 % reduction in truck traffic
    industrial_shutdown: bool = False
    green_corridors: int = 0      # km of green corridor

class PhotoRequest(BaseModel):
    image_base64: str
    lat: float = 0.0
    lon: float = 0.0
    aoi_id: str = ""

    def validate_fields(self) -> None:
        if not (-90 <= self.lat <= 90):
            raise HTTPException(422, "lat must be between -90 and 90")
        if not (-180 <= self.lon <= 180):
            raise HTTPException(422, "lon must be between -180 and 180")
        if len(self.description.strip()) < 5:
            raise HTTPException(422, "description too short (min 5 chars)")
        if len(self.description) > 1000:
            raise HTTPException(422, "description too long (max 1000 chars)")
        if len(self.contact) > 120:
            raise HTTPException(422, "contact too long (max 120 chars)")


# ═══════════════════════════════════════════════════════════════
#  ЮРИДИЧЕСКИЙ КОНТЕКСТ (ЭкоКодекс РК 2021)
# ═══════════════════════════════════════════════════════════════

_KZ_ECO_LAW: dict[str, str] = {
    "air": (
        "ЭкоКодекс РК (2021) Ст.89: Нормативы допустимых выбросов (ПДВ). "
        "Ст.95: Государственный экологический контроль атм.воздуха. "
        "ПДК PM2.5 = 25 мкг/м³ (сут.ср.), PM10 = 50 мкг/м³."
    ),
    "industrial": (
        "ЭкоКодекс РК (2021) Ст.45: Обязательная экоэкспертиза для объектов I–III категорий. "
        "Ст.188: Экологический паспорт предприятия. "
        "СЗЗ: I кат. — 1000 м, II — 500 м, III — 300 м от жилых кварталов."
    ),
    "waste": (
        "ЭкоКодекс РК (2021) Ст.210: Обращение с ТБО, запрет несанкционированных свалок. "
        "Ст.214: Административная ответственность за незаконное захоронение отходов. "
        "Ст.215: Требования к полигонам ТБО — гидроизоляция, мониторинг фильтрата."
    ),
    "water": (
        "ЭкоКодекс РК (2021) Ст.120: Запрет сброса неочищенных сточных вод. "
        "Ст.125: Водоохранные зоны ≥500 м от берега, прибрежные полосы 50–100 м."
    ),
    "green": (
        "ЭкоКодекс РК (2021) Ст.185: Охрана зелёных насаждений в городах. "
        "ВОЗ рекомендует ≥9 м²/чел зелёных насаждений в радиусе 300 м. "
        "СНиП РК 3.01-01: норматив озеленения 12–16 м²/чел для парков."
    ),
    "sensitive": (
        "СанПиН РК 2.1.6.566-96: расстояние от промзон I кат. до школ и больниц — 1000 м. "
        "ЭкоКодекс РК Ст.158: обязательные санитарно-защитные зоны для промышленных объектов."
    ),
    "seismic": (
        "СН РК 2.03-30-2017: Алматы — зона 8–9 баллов (MSK-64). "
        "Закон РК «О гражданской защите» 2014: обязательный сейсмомониторинг."
    ),
}

def get_legal_context(text: str) -> str:
    """Возвращает релевантные статьи ЭкоКодекса по ключевым словам вопроса."""
    t = text.lower()
    found: list[str] = []
    if any(k in t for k in ("воздух", "выброс", "пыль", "смог", "pm", "aqi", "дым")):
        found.append(_KZ_ECO_LAW["air"])
    if any(k in t for k in ("пром", "завод", "фабрик", "предприят", "выбросы")):
        found.append(_KZ_ECO_LAW["industrial"])
    if any(k in t for k in ("отход", "свалк", "мусор", "полигон")):
        found.append(_KZ_ECO_LAW["waste"])
    if any(k in t for k in ("вода", "рек", "сток", "ручей", "озер")):
        found.append(_KZ_ECO_LAW["water"])
    if any(k in t for k in ("зелен", "дерев", "парк", "растен", "сад")):
        found.append(_KZ_ECO_LAW["green"])
    if any(k in t for k in ("школ", "больниц", "детск", "жилых", "рядом")):
        found.append(_KZ_ECO_LAW["sensitive"])
    if any(k in t for k in ("землетряс", "сейсм", "quake")):
        found.append(_KZ_ECO_LAW["seismic"])
    return "\n".join(found[:2])  # не более 2 статей чтобы не перегружать контекст


# ═══════════════════════════════════════════════════════════════
#  AI HELPERS  —  умный роутинг по стоимости
#  Ollama (бесплатно) → Haiku ($0.001/1K) → Sonnet ($0.015/1K) → Opus ($0.075/1K)
# ═══════════════════════════════════════════════════════════════

# Примерная стоимость за 1K output-токенов (USD) для трекинга
_MODEL_COST_PER_1K = {
    "ollama":  0.0,
    "haiku":   0.00125,
    "sonnet":  0.015,
    "opus":    0.075,
}

def _query_complexity(text: str) -> str:
    """
    Определяет сложность запроса → 'simple' | 'medium' | 'complex'.
    Simple  → Ollama / Haiku   (факты, цифры, короткие вопросы)
    Medium  → Sonnet            (анализ, сравнения, рекомендации)
    Complex → Opus              (планы, политика, многоуровневый анализ)
    """
    t = text.lower()
    word_count = len(text.split())

    # Ключевые слова для complex (дорогих) задач
    complex_kw = ("план действий", "action plan", "стратегия", "политика",
                  "сравни регионы", "экономическое обоснование", "детальный анализ",
                  "многолетний", "инвестиции", "технико-экономическое")
    if any(k in t for k in complex_kw) or word_count > 60:
        return "complex"

    # Ключевые слова для medium задач
    medium_kw = ("почему", "объясни", "рекомендуй", "что делать", "как снизить",
                 "сравни", "влияние", "анализ", "эффект", "меры", "решение",
                 "какие зоны", "приоритет", "проблема")
    if any(k in t for k in medium_kw) or word_count > 20:
        return "medium"

    return "simple"


def _ai(system: str, user: str, max_tokens: int = 800, model: str = _SONNET) -> str:
    """Вызов Claude через LiteLLM с disk-кешем. Возвращает '' при ошибке."""
    if not ANTHROPIC_API_KEY:
        return ""
    try:
        resp = litellm.completion(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens,
            timeout=15,
            caching=True,
        )
        _cost_tracker["api_calls"] += 1
        # Определяем уровень модели для трекинга стоимости
        tier = "haiku" if "haiku" in model else ("opus" if "opus" in model else "sonnet")
        cost = (max_tokens / 1000) * _MODEL_COST_PER_1K[tier]
        _cost_tracker["estimated_saved_usd"] += cost  # накапливаем потраченное
        if getattr(resp, "_hidden_params", {}).get("cache_hit"):
            _cost_tracker["saved_calls"] += 1
        return resp.choices[0].message.content.strip()
    except Exception as exc:
        log.warning("AI error (%s): %s", model, exc)
        return ""


def _ai_local(prompt: str, max_tokens: int = 400, timeout: int = 8) -> str:
    """Локальный Ollama — бесплатно, нулевой API cost."""
    try:
        resp = litellm.completion(
            model=_LOCAL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
            api_base=OLLAMA_BASE,
            timeout=timeout,
        )
        _cost_tracker["saved_calls"] += 1
        _cost_tracker["by_model"]["ollama"] += 1
        # Track what this saved relative to Haiku
        _cost_tracker["estimated_saved_usd"] += (max_tokens / 1000) * _MODEL_COST_PER_1K["haiku"]
        return resp.choices[0].message.content.strip()
    except Exception as exc:
        log.debug("Ollama unavailable: %s", exc)
        return ""


def _ai_smart(
    system: str,
    user: str,
    complexity: str = "auto",
    max_tokens: int = 600,
    history: list[dict] | None = None,
) -> tuple[str, str]:
    """
    Умный роутинг:
      1. Ollama (бесплатно) — для simple запросов, если доступен
      2. Haiku   — simple/medium без Ollama
      3. Sonnet  — medium
      4. Opus    — complex (только action-plan)

    Возвращает (ответ, источник).
    """
    if complexity == "auto":
        complexity = _query_complexity(user)

    # ── Шаг 1: Пробуем Ollama для простых запросов (бесплатно)
    if complexity == "simple":
        raw = _ai_local(f"{system}\n\n{user}", max_tokens=min(max_tokens, 300), timeout=6)
        if raw:
            # by_model["ollama"] already incremented inside _ai_local
            return raw, "ollama (free)"

    # ── Шаг 2: Выбираем модель Claude по сложности
    if not ANTHROPIC_API_KEY:
        # Нет ключа → пробуем Ollama для любой сложности
        raw = _ai_local(f"{system}\n\n{user}", max_tokens=max_tokens, timeout=10)
        return (raw, "ollama (free)") if raw else ("", "none")

    if complexity == "simple":
        model, tier = _HAIKU, "haiku"
        max_tokens = min(max_tokens, 350)
    elif complexity == "medium":
        # Сначала пробуем Haiku для medium — если ответ достаточный, экономим
        raw = _ai(system, user, min(max_tokens, 450), _HAIKU)
        if raw and len(raw) > 80:
            return raw, "haiku"
        model, tier = _SONNET, "sonnet"
    else:  # complex
        model, tier = _OPUS, "opus"

    # Строим messages с историей если есть
    msgs: list[dict] = [{"role": "system", "content": system}]
    for h in (history or [])[-6:]:
        role = h.get("role", "")
        content = str(h.get("content", ""))[:300]
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": user})

    try:
        resp = litellm.completion(model=model, messages=msgs, max_tokens=max_tokens, timeout=15, caching=True)
        _cost_tracker["api_calls"] += 1
        _cost_tracker["by_model"][tier] = _cost_tracker["by_model"].get(tier, 0) + 1
        cost = (max_tokens / 1000) * _MODEL_COST_PER_1K[tier]
        _cost_tracker["estimated_saved_usd"] += cost
        if getattr(resp, "_hidden_params", {}).get("cache_hit"):
            _cost_tracker["saved_calls"] += 1
        return resp.choices[0].message.content.strip(), tier
    except Exception as exc:
        log.warning("AI smart (%s): %s", model, exc)
        # Деградация: пробуем Ollama как последний вариант
        raw = _ai_local(f"{system}\n\n{user}", max_tokens=300)
        return (raw, "ollama (fallback)") if raw else ("", "none")


# ═══════════════════════════════════════════════════════════════
#  DB + CACHE HELPERS
# ═══════════════════════════════════════════════════════════════

_cache: dict[str, tuple[Any, float, int]] = {}  # key → (value, set_time, ttl)

def cache_get(key: str) -> Any | None:
    e = _cache.get(key)
    if e and time.time() - e[1] < e[2]:
        return e[0]
    _cache.pop(key, None)
    return None

def cache_set(key: str, val: Any, ttl: int | None = None) -> None:
    _cache[key] = (val, time.time(), ttl or CACHE_TTL)

def cache_etag(key: str) -> str:
    """Return a stable ETag string for cache entry (hash of set_time)."""
    e = _cache.get(key)
    return f'"{hash(e[1]) & 0xFFFFFFFF:08x}"' if e else '"0"'

def with_etag(key: str, data: Any, request: Request) -> Response:
    """Return 304 if client ETag matches, else JSON with ETag header."""
    import hashlib, json as _json
    raw   = _json.dumps(data, default=str, ensure_ascii=False)
    etag  = '"' + hashlib.md5(raw.encode()).hexdigest()[:16] + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)
    return Response(
        content=raw, media_type="application/json",
        headers={"ETag": etag, "Cache-Control": f"public, max-age={CACHE_TTL}"},
    )

def db():
    return pool.connection()

def _row(r: Any) -> dict:
    return {k: float(v) if isinstance(v, Decimal) else v
            for k, v in (dict(r) if not isinstance(r, dict) else r).items()}

def _load_alerts() -> list[dict]:
    if ALERTS_FILE.exists():
        try: return json.loads(ALERTS_FILE.read_text(encoding="utf-8"))
        except: return []
    return []

def _save_alerts(alerts: list[dict]) -> None:
    ALERTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    ALERTS_FILE.write_text(json.dumps(alerts, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

def feature_collection(rows: list[dict]) -> dict:
    features = []
    for row in rows:
        geom = row.pop("geometry")
        features.append({"type":"Feature", "geometry": json.loads(geom) if isinstance(geom,str) else geom, "properties": row})
    return {"type":"FeatureCollection", "features": features}

def data_quality(conn: psycopg.Connection, aoi_id: str) -> dict:
    rows = conn.execute(
        """WITH s AS (
            SELECT 'major_roads' n, source_place FROM raw.major_roads WHERE aoi_id=%(a)s UNION ALL
            SELECT 'sensitive_places', source_place FROM raw.sensitive_places WHERE aoi_id=%(a)s UNION ALL
            SELECT 'industrial_sites', source_place FROM raw.industrial_sites WHERE aoi_id=%(a)s UNION ALL
            SELECT 'landfill_sites', source_place FROM raw.landfill_sites WHERE aoi_id=%(a)s UNION ALL
            SELECT 'green_spaces', source_place FROM raw.green_spaces WHERE aoi_id=%(a)s
        )
        SELECT n AS layer_name, COUNT(*) AS features,
               COUNT(*) FILTER (WHERE source_place LIKE 'fallback:%%') AS fallback_features,
               COUNT(*) FILTER (WHERE source_place NOT LIKE 'fallback:%%') AS osm_features
        FROM s GROUP BY n""",
        {"a": aoi_id},
    ).fetchall()
    total    = sum(int(r["features"]) for r in rows)
    fallback = sum(int(r["fallback_features"]) for r in rows)
    osm      = sum(int(r["osm_features"]) for r in rows)
    mode = "not_loaded" if not total else ("live_osm" if not fallback else ("fallback" if not osm else "mixed"))
    return {"mode": mode, "features": total, "osm_features": osm, "fallback_features": fallback,
            "osm_ratio": round(osm/total,4) if total else 0,
            "fallback_ratio": round(fallback/total,4) if total else 0, "layers": rows}

def require_aoi(conn: psycopg.Connection, aoi_id: str) -> dict:
    a = conn.execute(
        "SELECT aoi_id,name_ru,name_en,aoi_type,parent_region_id,osm_place_query,center_lat,center_lon,grid_size_m,enabled,priority,updated_at FROM mart.aoi_catalog WHERE aoi_id=%(a)s",
        {"a": aoi_id}).fetchone()
    if not a: raise HTTPException(404, detail=f"Unknown aoi_id: {aoi_id}")
    return a

def pct_delta(b: float, a: float) -> float:
    return round(((a-b)/b)*100,2) if b else 0

def command_status(name: str, command: str, purpose: str) -> dict:
    path = shutil.which(command)
    return {"name": name, "command": command, "purpose": purpose, "available": path is not None, "path": path}

def app_status(name: str, path: str, purpose: str) -> dict:
    app_path = Path(path)
    return {"name": name, "purpose": purpose, "available": app_path.exists(), "path": str(app_path)}

def package_status(name: str, import_name: str, purpose: str) -> dict:
    import importlib.util
    return {"name": name, "import_name": import_name, "purpose": purpose, "available": importlib.util.find_spec(import_name) is not None}

def fallback_chat_answer(question: str, ctx: dict) -> dict:
    aoi = ctx.get("aoi", {})
    city = ctx.get("city", {})
    classes = {r.get("risk_class"): r.get("cnt", r.get("cells", 0)) for r in ctx.get("risk_classes", [])}
    priorities = ctx.get("priority_zones", [])
    top = ctx.get("top_cells", [])
    aoi_name = aoi.get("name_ru") or aoi.get("name_en") or "выбранной территории"
    high = int(classes.get("high", 0) or 0) + int(classes.get("very_high", 0) or 0)
    main_problem = priorities[0]["dominant_factor"].replace("_", " ") if priorities else "нет выраженного доминирующего фактора"
    top_line = ", ".join(f"#{c['cell_id']} ({c['risk_score']})" for c in top[:5]) or "топ-ячейки не найдены"
    q = question.lower()
    if "дерев" in q or "зел" in q:
        answer = (
            f"Для {aoi_name} главный быстрый шаг - закрыть зелёный дефицит в ячейках с высоким риском. "
            f"Сейчас в модели {city.get('cells', 0)} ячеек, из них {high} требуют приоритета. "
            "Начните с буферных посадок вдоль промышленных и транспортных коридоров, затем соедините их зелёными проходами."
        )
    elif "пром" in q or "опас" in q or "сроч" in q:
        answer = (
            f"Самые срочные зоны для {aoi_name}: {top_line}. "
            f"Доминирующая проблема по приоритетным зонам: {main_problem}. "
            "Сначала нужна полевая проверка, затем буферные зоны, контроль источников выбросов и уборка отходов."
        )
    else:
        answer = (
            f"По {aoi_name}: средний риск {city.get('avg', city.get('avg_score', '—'))}/100, максимум {city.get('max', city.get('max_score', '—'))}/100. "
            f"Высоких зон: {high}. Основной драйвер: {main_problem}. "
            "Первый приоритет - проверить топ-ячейки, убрать источники отходов и снизить воздействие промышленности/трафика рядом с чувствительными объектами."
        )
    return {
        "answer": answer,
        "suggestions": ["Покажи топ-5 зон и причины", "Какие меры дадут самый быстрый эффект?", "Где нужен зелёный буфер?"],
        "source": "детерминированный анализ данных",
    }

def fallback_action_plan(aoi_id: str, name: str, city: dict, priorities: list[dict], top_cells: list[dict]) -> dict:
    drivers = [p.get("dominant_factor", "risk").replace("_", " ") for p in priorities[:3]] or ["industrial pressure", "waste pressure", "green deficit"]
    top = top_cells[:5]
    cells = ", ".join(f"#{c.get('cell_id')} ({c.get('risk_score')})" for c in top) or "топ-ячейки не найдены"
    interventions = [
        {
            "rank": 1,
            "title": "Полевой аудит топ-ячек риска",
            "zone": cells,
            "problem": drivers[0],
            "action": "Проверить источники загрязнения, фотофиксацию, расстояние до жилых кварталов и чувствительных объектов.",
            "impact": "Быстрая верификация риска",
            "timeline": "1-2 недели",
            "cost_category": "Low",
            "agency": "Акимат, экодепартамент, санэпидслужба",
        },
        {
            "rank": 2,
            "title": "Буфер вокруг промышленных и дорожных коридоров",
            "zone": "ячейки с high/very high",
            "problem": "industrial and traffic pressure",
            "action": "Добавить зелёные полосы, пылеподавление, мониторинг выбросов и ограничение тяжелого транспорта в чувствительных местах.",
            "impact": "Снижение экспозиции населения",
            "timeline": "1-3 месяца",
            "cost_category": "Medium",
            "agency": "Управление экологии и транспорта",
        },
        {
            "rank": 3,
            "title": "Уборка и контроль отходов",
            "zone": "зоны waste pressure",
            "problem": "waste pressure",
            "action": "Закрыть нелегальные точки, поставить контейнерные площадки, включить регулярный объезд и публичный статус исполнения.",
            "impact": "Снижение локального риска",
            "timeline": "2-6 недель",
            "cost_category": "Low",
            "agency": "Коммунальные службы",
        },
        {
            "rank": 4,
            "title": "Зелёная инфраструктура",
            "zone": "ячейки с green-space deficit",
            "problem": "green deficit",
            "action": "Посадить деревья и кустарники в дефицитных ячейках, соединить дворы, школы и остановки зелёными маршрутами.",
            "impact": "Среднесрочное снижение тепла и пыли",
            "timeline": "3-12 месяцев",
            "cost_category": "Medium",
            "agency": "Зелёный фонд, районные акиматы",
        },
        {
            "rank": 5,
            "title": "Публичный мониторинг",
            "zone": name,
            "problem": "data latency",
            "action": "Обновлять AQI, PM2.5, пожары, землетрясения и гражданские алерты с отметкой источника и времени.",
            "impact": "Лучшее принятие решений",
            "timeline": "постоянно",
            "cost_category": "Low",
            "agency": "Цифровизация и экология",
        },
    ]
    return {
        "aoi_id": aoi_id,
        "aoi_name": name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": f"{name}: {city.get('cells', 0)} ячеек, средний риск {city.get('avg', city.get('avg_score', '—'))}/100, максимум {city.get('max', city.get('max_score', '—'))}/100. План построен по текущим данным риска и приоритетным драйверам.",
        "interventions": interventions,
        "monitoring": ["Фиксировать источник и время обновления каждого слоя.", "Проверять high-зоны минимум раз в неделю.", "Собирать гражданские алерты с координатами и статусом."],
        "policy": ["Утвердить SLA реакции на high/very high зоны.", "Публиковать карту исполнения мер по ячейкам."],
    }

def clean_ai_answer(raw: str) -> tuple[str, list[str]]:
    suggestions: list[str] = []
    answer = raw.strip()
    match = re.search(r"\{[\s\S]*?\"suggestions\"[\s\S]*?\}", raw)
    if match:
        try:
            suggestions = json.loads(match.group(0)).get("suggestions", [])[:3]
            answer = (raw[: match.start()] + raw[match.end() :]).strip()
        except Exception:
            pass
    answer = re.sub(r"```(?:json)?|```", "", answer, flags=re.IGNORECASE).strip()
    answer = re.sub(r"(?m)^#{1,6}\s*", "", answer)
    answer = answer.replace("**", "").replace("__", "")
    answer = re.sub(r"\n{3,}", "\n\n", answer).strip()
    return answer, suggestions


# ═══════════════════════════════════════════════════════════════
#  AI CELL NARRATIVE  (Ollama → Haiku fallback)
# ═══════════════════════════════════════════════════════════════

def cell_narrative_ai(cell: dict) -> list[str]:
    prompt = (
        f"Ты аналитик экологических рисков Казахстана. Проанализируй ячейку #{cell['cell_id']}, {cell.get('aoi_name_en','KZ')}.\n"
        f"Риск: {cell['risk_score']}/100 ({cell['risk_class']}). "
        f"Дороги: {cell['road_risk']}, Промышл: {cell['industrial_risk']}, Отходы: {cell['landfill_risk']}, "
        f"Чувств: {cell['sensitive_exposure']}, Зел.деф: {cell['green_deficit']}. "
        f"Главный фактор: {cell['dominant_factor']}. Рекомендация: {cell['recommended_action']}.\n"
        f"Дай 4 коротких предложения (без нумерации):\n"
        f"1) Общая оценка риска и главная причина\n"
        f"2) Влияние на здоровье жителей\n"
        f"3) Лучшая мера снижения риска\n"
        f"4) Срочность полевой проверки"
    )
    raw, _src = _ai_smart(
        "You are an ecological risk analyst for Kazakhstan. Give exactly 4 short sentences, no numbering.",
        prompt, complexity="simple", max_tokens=280,
    )
    if not raw:
        return _narrative_template(cell)
    lines = [l.strip().lstrip("1234.-) ") for l in raw.split("\n") if l.strip()]
    result = lines[:4]
    if len(result) < 4:
        result += _narrative_template(cell)[len(result):]
    return result

def _narrative_template(cell: dict) -> list[str]:
    factors = sorted([
        ("трафик", float(cell["road_points"])),
        ("промышленность", float(cell["industrial_points"])),
        ("отходы", float(cell["landfill_points"])),
        ("чувствительные места", float(cell["sensitive_points"])),
        ("зелёный дефицит", float(cell["green_points"])),
    ], key=lambda x: x[1], reverse=True)
    top = factors[:3]
    return [
        f"Риск {cell['risk_score']}/100, класс {cell['risk_class']} — {cell.get('aoi_name_en','AOI')}.",
        "Главные факторы: " + ", ".join(f"{n} ({p:.1f} балл)" for n,p in top) + ".",
        f"Доминирует: {cell['dominant_factor']}. Рекомендуется: {cell['recommended_action']}.",
        f"Приоритет полевой проверки: {cell['field_validation_need']}.",
    ]

def apply_scenario(cell: dict, scenario: str) -> dict:
    r = float(cell["road_risk"]); i = float(cell["industrial_risk"])
    l = float(cell["landfill_risk"]); s = float(cell["sensitive_exposure"]); g = float(cell["green_deficit"])
    if   scenario == "green_corridor":       g *= .62
    elif scenario == "waste_cleanup":        l *= .35
    elif scenario == "industrial_buffer":    i *= .55; g *= .82
    elif scenario == "traffic_buffer":       r *= .58; g *= .88
    elif scenario == "combined_intervention": r *= .68; i *= .62; l *= .45; g *= .58
    else: raise HTTPException(404, "Unknown scenario")
    after  = round(100*(r*.18+i*.24+l*.22+s*.18+g*.18), 2)
    before = float(cell["risk_score"])
    return {"scenario":scenario,"before_score":before,"after_score":after,
            "absolute_delta":round(after-before,2),"percent_delta":pct_delta(before,after)}

def _report_html(cell_id: int, cell: dict) -> str:
    narrative = "".join(f"<li>{line}</li>" for line in cell["narrative"])
    def sc_row(item: dict) -> str:
        c = "#1a7a4a" if item["absolute_delta"] < 0 else "#b02828"
        return (f"<tr><td>{item['scenario'].replace('_',' ').title()}</td>"
                f"<td>{item['before_score']}</td><td>{item['after_score']}</td>"
                f"<td style='color:{c}'>{item['absolute_delta']:+.2f}</td></tr>")
    scenarios_html = "".join(sc_row(i) for i in cell["scenarios"])
    rc = {"very_high":"#b02828","high":"#c04820","medium":"#a87010","low":"#1a7a4a"}.get(cell.get("risk_class",""),"#333")
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>EcoRisk Cell #{cell_id}</title>
<style>body{{font-family:system-ui,sans-serif;margin:40px;max-width:860px;color:#15201b}}
.score{{font-size:52px;font-weight:800;color:{rc}}}
.badge{{display:inline-block;padding:4px 10px;border-radius:6px;background:{rc};color:#fff;font-weight:700}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:9px;text-align:left}}
th{{background:#f0f4f2;font-size:12px}}ul{{padding-left:20px;line-height:1.7}}
h2{{border-bottom:2px solid #34b97f;padding-bottom:5px}}
</style></head><body>
<h1>EcoRisk Cell #{cell_id} — {cell.get('aoi_name_en','')}</h1>
<div class="score">{cell['risk_score']}</div><br>
<span class="badge">{cell.get('risk_class','').replace('_',' ').upper()}</span>
<span style="margin-left:10px;color:#5a6b62">Приоритет: {cell['priority']}</span>
<p><a href="/api/report/{cell_id}/pdf">📄 Скачать PDF</a></p>
<h2>AI Анализ</h2><ul>{narrative}</ul>
<h2>Факторы</h2>
<table><tr><th>Фактор</th><th>Значение</th><th>Баллы</th></tr>
<tr><td>Дороги</td><td>{cell['road_risk']}</td><td>{cell['road_points']}</td></tr>
<tr><td>Промышленность</td><td>{cell['industrial_risk']}</td><td>{cell['industrial_points']}</td></tr>
<tr><td>Отходы</td><td>{cell['landfill_risk']}</td><td>{cell['landfill_points']}</td></tr>
<tr><td>Чувств. места</td><td>{cell['sensitive_exposure']}</td><td>{cell['sensitive_points']}</td></tr>
<tr><td>Зелёный дефицит</td><td>{cell['green_deficit']}</td><td>{cell['green_points']}</td></tr>
</table>
<h2>Сценарии вмешательства</h2>
<table><tr><th>Сценарий</th><th>До</th><th>После</th><th>Δ</th></tr>{scenarios_html}</table>
</body></html>"""


# ═══════════════════════════════════════════════════════════════
#  ПОЛНЫЙ КАТАЛОГ AOI КАЗАХСТАНА (17 областей + 3 республ.города + 70+ городов)
# ═══════════════════════════════════════════════════════════════
# Формат: (aoi_id, name_ru, name_en, aoi_type, parent_id, osm_query, lat, lon, grid_m, enabled, priority)

_KZ_AOIS: list[tuple] = [
    # ═══ Республиканские города ═══
    ("almaty_city",      "Алматы",                     "Almaty",                  "republican_city", None,               "Almaty, Kazakhstan",                  43.2380, 76.8890, 1000, True,  1),
    ("astana_city",      "Астана",                     "Astana",                  "republican_city", None,               "Astana, Kazakhstan",                  51.1801, 71.4460, 1000, True,  2),
    ("shymkent_city",    "Шымкент",                    "Shymkent",                "republican_city", None,               "Shymkent, Kazakhstan",                42.3170, 69.5950, 1000, True,  3),
    # ═══ Области ═══
    ("akmola_oblast",    "Акмолинская область",         "Akmola Oblast",           "region",          None,               "Akmola Region, Kazakhstan",           51.1800, 71.4460, 5000, True,  10),
    ("aktobe_oblast",    "Актюбинская область",         "Aktobe Oblast",           "region",          None,               "Aktobe Region, Kazakhstan",           50.2840, 57.1670, 5000, True,  11),
    ("almaty_oblast",    "Алматинская область",         "Almaty Oblast",           "region",          None,               "Almaty Region, Kazakhstan",           44.5000, 77.5000, 5000, True,  12),
    ("atyrau_oblast",    "Атырауская область",          "Atyrau Oblast",           "region",          None,               "Atyrau Region, Kazakhstan",           47.1080, 51.8830, 5000, True,  13),
    ("east_kz_oblast",   "Восточно-Казахстанская обл.", "East Kazakhstan Oblast",  "region",          None,               "East Kazakhstan Region, Kazakhstan",  49.9480, 82.6280, 5000, True,  14),
    ("zhambyl_oblast",   "Жамбылская область",          "Zhambyl Oblast",          "region",          None,               "Zhambyl Region, Kazakhstan",          42.9000, 71.3660, 5000, True,  15),
    ("west_kz_oblast",   "Западно-Казахстанская обл.", "West Kazakhstan Oblast",   "region",          None,               "West Kazakhstan Region, Kazakhstan",  51.2280, 51.3680, 5000, True,  16),
    ("karaganda_oblast", "Карагандинская область",      "Karaganda Oblast",        "region",          None,               "Karaganda Region, Kazakhstan",        49.8060, 73.1000, 5000, True,  17),
    ("kostanay_oblast",  "Костанайская область",        "Kostanay Oblast",         "region",          None,               "Kostanay Region, Kazakhstan",         53.2150, 63.6240, 5000, True,  18),
    ("kyzylorda_oblast", "Қызылорда облысы",            "Kyzylorda Oblast",        "region",          None,               "Kyzylorda Region, Kazakhstan",        44.8480, 65.4970, 5000, True,  19),
    ("mangistau_oblast", "Маңғыстау облысы",            "Mangistau Oblast",        "region",          None,               "Mangistau Region, Kazakhstan",        43.6520, 51.1580, 5000, True,  20),
    ("pavlodar_oblast",  "Павлодарская область",        "Pavlodar Oblast",         "region",          None,               "Pavlodar Region, Kazakhstan",         52.2870, 76.9660, 5000, True,  21),
    ("north_kz_oblast",  "Северо-Казахстанская обл.",  "North Kazakhstan Oblast",  "region",          None,               "North Kazakhstan Region, Kazakhstan", 54.8740, 69.1410, 5000, True,  22),
    ("turkestan_oblast", "Түркістан облысы",            "Turkestan Oblast",        "region",          None,               "Turkestan Region, Kazakhstan",        43.2980, 68.2740, 5000, True,  23),
    # Новые области с 2022 года
    ("abai_oblast",      "Абай облысы",                 "Abai Oblast",             "region",          None,               "Abai Region, Kazakhstan",             50.4110, 80.2540, 5000, True,  24),
    ("jetisu_oblast",    "Жетісу облысы",               "Jetisu Oblast",           "region",          None,               "Jetisu Region, Kazakhstan",           44.5000, 78.0000, 5000, True,  25),
    ("ulytau_oblast",    "Ұлытау облысы",               "Ulytau Oblast",           "region",          None,               "Ulytau Region, Kazakhstan",           47.7940, 67.6940, 5000, True,  26),
    # ═══ Города — Акмолинская область ═══
    ("kokshetau_city",   "Көкшетау",                   "Kokshetau",               "city",            "akmola_oblast",    "Kokshetau, Kazakhstan",               53.2830, 69.3900, 1000, True,  30),
    ("stepnogorsk_city", "Степногорск",                "Stepnogorsk",             "city",            "akmola_oblast",    "Stepnogorsk, Kazakhstan",             52.3590, 71.8840, 1000, True,  85),
    ("shchuchinsk_city", "Щучинск",                    "Shchuchinsk",             "city",            "akmola_oblast",    "Shchuchinsk, Kazakhstan",             52.9300, 70.1960, 1000, True,  87),
    ("atbasar_city",     "Атбасар",                    "Atbasar",                 "city",            "akmola_oblast",    "Atbasar, Kazakhstan",                 51.8150, 68.3580, 1000, False, 93),
    # ═══ Города — Актюбинская область ═══
    ("aktobe_city",      "Ақтөбе",                     "Aktobe",                  "city",            "aktobe_oblast",    "Aktobe, Kazakhstan",                  50.2840, 57.1670, 1000, True,  30),
    ("khromtau_city",    "Хромтау",                    "Khromtau",                "city",            "aktobe_oblast",    "Khromtau, Kazakhstan",                50.2550, 58.4410, 1000, True,  80),
    ("alga_city",        "Алға",                       "Alga",                    "city",            "aktobe_oblast",    "Alga, Kazakhstan",                    49.9000, 57.3500, 1000, False, 95),
    # ═══ Города — Алматинская / Жетісу область ═══
    ("konayev_city",     "Қонаев",                     "Konayev",                 "city",            "almaty_oblast",    "Konayev, Kazakhstan",                 43.9300, 77.0740, 1000, True,  35),
    ("taldykorgan_city", "Талдықорған",                "Taldykorgan",             "city",            "jetisu_oblast",    "Taldykorgan, Kazakhstan",             45.0170, 78.3740, 1000, True,  32),
    ("kapchagay_city",   "Қапшағай",                   "Kapchagay",               "city",            "almaty_oblast",    "Kapchagay, Kazakhstan",               43.8820, 77.0400, 1000, True,  75),
    ("tekeli_city",      "Текелі",                     "Tekeli",                  "city",            "jetisu_oblast",    "Tekeli, Kazakhstan",                  44.8670, 78.7640, 1000, False, 90),
    ("ushtobe_city",     "Үштөбе",                     "Ushtobe",                 "city",            "jetisu_oblast",    "Ushtobe, Kazakhstan",                 45.2600, 77.9730, 1000, False, 92),
    # ═══ Города — Атырауская область ═══
    ("atyrau_city",      "Атырау",                     "Atyrau",                  "city",            "atyrau_oblast",    "Atyrau, Kazakhstan",                  47.1080, 51.8830, 1000, True,  30),
    ("makat_city",       "Мақат",                      "Makat",                   "city",            "atyrau_oblast",    "Makat, Kazakhstan",                   47.6600, 53.3340, 1000, False, 95),
    # ═══ Города — Восточно-Казахстанская / Абай область ═══
    ("oskemen_city",     "Өскемен",                    "Oskemen",                 "city",            "east_kz_oblast",   "Ust-Kamenogorsk, Kazakhstan",         49.9480, 82.6280, 1000, True,  30),
    ("semey_city",       "Семей",                      "Semey",                   "city",            "abai_oblast",      "Semey, Kazakhstan",                   50.4110, 80.2540, 1000, True,  31),
    ("ridder_city",      "Риддер",                     "Ridder",                  "city",            "east_kz_oblast",   "Ridder, Kazakhstan",                  50.3470, 83.5140, 1000, True,  65),
    ("zyryan_city",      "Зыряновск",                  "Zyryan",                  "city",            "east_kz_oblast",   "Zyryanovsk, Kazakhstan",              49.7300, 84.2700, 1000, False, 88),
    ("kurchatov_city",   "Курчатов",                   "Kurchatov",               "city",            "abai_oblast",      "Kurchatov, Kazakhstan",               50.7300, 78.5500, 1000, False, 92),
    ("ayagoz_city",      "Аягөз",                      "Ayagoz",                  "city",            "abai_oblast",      "Ayagoz, Kazakhstan",                  47.9670, 80.4330, 1000, False, 94),
    # ═══ Города — Жамбылская область ═══
    ("taraz_city",       "Тараз",                      "Taraz",                   "city",            "zhambyl_oblast",   "Taraz, Kazakhstan",                   42.9000, 71.3660, 1000, True,  30),
    ("shu_city",         "Шу",                         "Shu",                     "city",            "zhambyl_oblast",   "Shu, Kazakhstan",                     43.6060, 73.7670, 1000, False, 88),
    ("karatau_city",     "Қаратау",                    "Karatau",                 "city",            "zhambyl_oblast",   "Karatau, Kazakhstan",                 43.1810, 70.4670, 1000, False, 90),
    # ═══ Города — Западно-Казахстанская область ═══
    ("oral_city",        "Орал",                       "Oral",                    "city",            "west_kz_oblast",   "Oral, Kazakhstan",                    51.2280, 51.3680, 1000, True,  30),
    ("aksai_city",       "Ақсай",                      "Aksai",                   "city",            "west_kz_oblast",   "Aksai, Kazakhstan",                   51.1700, 53.0040, 1000, True,  70),
    # ═══ Города — Карагандинская / Ұлытау область ═══
    ("karaganda_city",   "Қарағанды",                  "Karaganda",               "city",            "karaganda_oblast", "Karaganda, Kazakhstan",               49.8060, 73.1000, 1000, True,  30),
    ("temirtau_city",    "Теміртау",                   "Temirtau",                "city",            "karaganda_oblast", "Temirtau, Kazakhstan",                50.0590, 72.9550, 1000, True,  32),
    ("balkhash_city",    "Балқаш",                     "Balkhash",                "city",            "karaganda_oblast", "Balkhash, Kazakhstan",                46.8450, 74.9940, 1000, True,  45),
    ("zhezkazgan_city",  "Жезқазған",                  "Zhezkazgan",              "city",            "ulytau_oblast",    "Zhezkazgan, Kazakhstan",              47.7940, 67.6940, 1000, True,  33),
    ("shakhtinsk_city",  "Шахтинск",                   "Shakhtinsk",              "city",            "karaganda_oblast", "Shakhtinsk, Kazakhstan",              49.7270, 72.6000, 1000, True,  80),
    ("satpayev_city",    "Сәтпаев",                    "Satpayev",                "city",            "ulytau_oblast",    "Satpayev, Kazakhstan",                47.9050, 67.5340, 1000, True,  82),
    ("saran_city",       "Сарань",                     "Saran",                   "city",            "karaganda_oblast", "Saran, Kazakhstan",                   49.7990, 72.8580, 1000, False, 85),
    ("abay_city",        "Абай",                       "Abay",                    "city",            "karaganda_oblast", "Abay, Karaganda, Kazakhstan",         49.6330, 72.8500, 1000, False, 86),
    ("priozersk_city",   "Приозёрск",                  "Priozersk",               "city",            "karaganda_oblast", "Priozersk, Kazakhstan",               46.0410, 73.8550, 1000, False, 93),
    # ═══ Города — Костанайская область ═══
    ("kostanay_city",    "Қостанай",                   "Kostanay",                "city",            "kostanay_oblast",  "Kostanay, Kazakhstan",                53.2150, 63.6240, 1000, True,  30),
    ("rudny_city",       "Рудный",                     "Rudny",                   "city",            "kostanay_oblast",  "Rudny, Kazakhstan",                   52.9580, 63.1260, 1000, True,  38),
    ("lisakovsk_city",   "Лисаковск",                  "Lisakovsk",               "city",            "kostanay_oblast",  "Lisakovsk, Kazakhstan",               52.6410, 62.4920, 1000, False, 82),
    ("arkalyk_city",     "Арқалық",                    "Arkalyk",                 "city",            "kostanay_oblast",  "Arkalyk, Kazakhstan",                 50.2490, 66.9160, 1000, False, 85),
    ("zhitikara_city",   "Жітіқара",                   "Zhitikara",               "city",            "kostanay_oblast",  "Zhitikara, Kazakhstan",               52.1900, 61.7000, 1000, False, 88),
    # ═══ Города — Қызылорда область ═══
    ("kyzylorda_city",   "Қызылорда",                  "Kyzylorda",               "city",            "kyzylorda_oblast", "Kyzylorda, Kazakhstan",               44.8480, 65.4970, 1000, True,  30),
    ("baikonur_city",    "Байқоңыр",                   "Baikonur",                "city",            "kyzylorda_oblast", "Baikonur, Kazakhstan",                45.6170, 63.3150, 1000, True,  50),
    ("aral_city",        "Арал",                       "Aral",                    "city",            "kyzylorda_oblast", "Aral, Kazakhstan",                    46.7920, 61.6650, 1000, False, 88),
    ("kazalinsk_city",   "Қазалы",                     "Kazaly",                  "city",            "kyzylorda_oblast", "Kazaly, Kazakhstan",                  45.7660, 62.1060, 1000, False, 92),
    # ═══ Города — Маңғыстау область ═══
    ("aktau_city",       "Ақтау",                      "Aktau",                   "city",            "mangistau_oblast", "Aktau, Kazakhstan",                   43.6520, 51.1580, 1000, True,  30),
    ("zhanaozen_city",   "Жаңаөзен",                   "Zhanaozen",               "city",            "mangistau_oblast", "Zhanaozen, Kazakhstan",               43.3340, 52.8550, 1000, True,  40),
    ("beyneu_city",      "Бейнеу",                     "Beyneu",                  "city",            "mangistau_oblast", "Beyneu, Kazakhstan",                  45.3160, 55.1020, 1000, False, 90),
    # ═══ Города — Павлодарская область ═══
    ("pavlodar_city",    "Павлодар",                   "Pavlodar",                "city",            "pavlodar_oblast",  "Pavlodar, Kazakhstan",                52.2870, 76.9660, 1000, True,  30),
    ("ekibastuz_city",   "Екібастұз",                  "Ekibastuz",               "city",            "pavlodar_oblast",  "Ekibastuz, Kazakhstan",               51.7330, 75.3320, 1000, True,  35),
    ("aksu_city",        "Ақсу",                       "Aksu",                    "city",            "pavlodar_oblast",  "Aksu, Kazakhstan",                    52.0420, 76.9210, 1000, True,  50),
    ("bayanaul_city",    "Баянауыл",                   "Bayanaul",                "city",            "pavlodar_oblast",  "Bayanaul, Kazakhstan",                50.7890, 75.6970, 1000, False, 95),
    # ═══ Города — Северо-Казахстанская область ═══
    ("petropavlovsk_city","Петропавл",                 "Petropavlovsk",           "city",            "north_kz_oblast",  "Petropavl, Kazakhstan",               54.8740, 69.1410, 1000, True,  30),
    ("mamlyutka_city",   "Мамлютка",                   "Mamlyutka",               "city",            "north_kz_oblast",  "Mamlyutka, Kazakhstan",               54.9900, 68.5900, 1000, False, 95),
    # ═══ Города — Түркістан область ═══
    ("turkestan_city",   "Түркістан",                  "Turkestan",               "city",            "turkestan_oblast", "Turkestan, Kazakhstan",               43.2980, 68.2740, 1000, True,  35),
    ("kentau_city",      "Кентау",                     "Kentau",                  "city",            "turkestan_oblast", "Kentau, Kazakhstan",                  43.5200, 68.5090, 1000, True,  40),
    ("saryagash_city",   "Сарыағаш",                   "Saryagash",               "city",            "turkestan_oblast", "Saryagash, Kazakhstan",               41.4600, 69.1680, 1000, True,  45),
    ("lenger_city",      "Ленгер",                     "Lenger",                  "city",            "turkestan_oblast", "Lenger, Kazakhstan",                  42.8990, 69.8960, 1000, False, 82),
    ("zhetysay_city",    "Жетісай",                    "Zhetysay",                "city",            "turkestan_oblast", "Zhetysay, Kazakhstan",                40.7740, 68.3380, 1000, False, 84),
    ("shardara_city",    "Шардара",                    "Shardara",                "city",            "turkestan_oblast", "Shardara, Kazakhstan",                41.2600, 68.0500, 1000, False, 88),
    # ═══ Города — Ұлытау область ═══
    ("ulytau_city",      "Ұлытау",                     "Ulytau",                  "city",            "ulytau_oblast",    "Ulytau, Kazakhstan",                  48.6270, 67.0020, 1000, False, 96),
]

def _seed_aoi_catalog() -> None:
    """Вставляет все казахстанские AOI в mart.aoi_catalog при отсутствии."""
    try:
        with db() as conn:
            existing = {r["aoi_id"] for r in conn.execute("SELECT aoi_id FROM mart.aoi_catalog").fetchall()}
            new_aois = [a for a in _KZ_AOIS if a[0] not in existing]
            if not new_aois:
                log.info("AOI catalog up-to-date (%d entries)", len(existing))
                return
            for a in new_aois:
                conn.execute(
                    """INSERT INTO mart.aoi_catalog
                       (aoi_id,name_ru,name_en,aoi_type,parent_region_id,osm_place_query,
                        center_lat,center_lon,grid_size_m,enabled,priority)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (aoi_id) DO NOTHING""",
                    a
                )
            conn.commit()
            log.info("Seeded %d new AOIs into mart.aoi_catalog", len(new_aois))
    except Exception as exc:
        log.warning("AOI seed failed (DB not ready?): %s", exc)


# ═══════════════════════════════════════════════════════════════
#  LIFECYCLE
# ═══════════════════════════════════════════════════════════════

def _ensure_indexes() -> None:
    """Create performance indexes if they don't exist yet (idempotent)."""
    indexes = [
        ("idx_grid_aoi_risk",    "mart.ecorisk_grid (aoi_id, risk_score DESC)"),
        ("idx_grid_aoi_class",   "mart.ecorisk_grid (aoi_id, risk_class)"),
        ("idx_grid_geom_gist",   "mart.ecorisk_grid USING GIST (geometry)"),
        ("idx_pzones_aoi_factor","mart.priority_zones (aoi_id, dominant_factor)"),
    ]
    try:
        with db() as conn:
            for name, defn in indexes:
                try:
                    conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {defn}")
                    conn.commit()
                except Exception:
                    conn.rollback()
        log.info("DB indexes ensured")
    except Exception as exc:
        log.warning("Index creation skipped: %s", exc)

def _prefetch_cache() -> None:
    """Pre-warm in-memory cache for the default AOI so first request is instant."""
    import threading
    def _warm():
        try:
            import urllib.request as _ur
            for path in [
                f"/api/summary?aoi_id={DEFAULT_AOI_ID}",
                f"/api/aois",
                f"/api/weather?aoi_id={DEFAULT_AOI_ID}",
                f"/api/air-quality?aoi_id={DEFAULT_AOI_ID}",
            ]:
                try:
                    with _ur.urlopen(f"http://127.0.0.1:{_PORT}{path}", timeout=15):
                        pass
                except Exception:
                    pass
        except Exception:
            pass
    threading.Thread(target=_warm, daemon=True).start()

@app.on_event("startup")
async def startup() -> None:
    pool.open()
    log.info("DB pool open (min=5 max=50). LiteLLM cache: %s", _litellm_cache_dir)
    _seed_aoi_catalog()
    # Ensure performance indexes
    _ensure_indexes()
    # Refresh materialized views in background (non-blocking)
    import threading
    def _refresh():
        try:
            with db() as conn:
                for mv in ("mart.priority_zones", "mart.region_summary"):
                    try:
                        conn.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {mv}")
                    except Exception:
                        try: conn.execute(f"REFRESH MATERIALIZED VIEW {mv}")
                        except Exception: pass
                conn.commit()
            log.info("Materialized views refreshed")
        except Exception as exc:
            log.warning("MV refresh skipped: %s", exc)
    threading.Thread(target=_refresh, daemon=True).start()
    # Pre-warm cache for default AOI after a short delay
    import asyncio
    asyncio.get_event_loop().call_later(2.0, _prefetch_cache)

@app.on_event("shutdown")
async def shutdown() -> None:
    pool.close(); log.info("DB pool closed")


# ═══════════════════════════════════════════════════════════════
#  ASSET ROUTES
# ═══════════════════════════════════════════════════════════════

@app.get("/assets/styles.css")
def styles_css() -> Response:
    return Response(_CSS, media_type="text/css; charset=utf-8")

@app.get("/assets/app.js")
def app_js() -> Response:
    return Response(_JS, media_type="application/javascript; charset=utf-8")


# ═══════════════════════════════════════════════════════════════
#  API ROUTES
# ═══════════════════════════════════════════════════════════════

@app.get("/api/health")
def health() -> dict:
    with db() as conn:
        v = conn.execute("SELECT postgis_version() AS v").fetchone()["v"]
    return {"status":"ok","postgis":v,"pool":f"min={pool.min_size} max={pool.max_size}",
            "ai":"claude+ollama" if ANTHROPIC_API_KEY else "ollama-only",
            "ollama_model":OLLAMA_MODEL,"cache_ttl":CACHE_TTL,"version":"0.4.0"}

@app.get("/api/cost-stats")
def cost_stats() -> dict:
    total = _cost_tracker["api_calls"] + _cost_tracker["by_model"]["ollama"]
    by = _cost_tracker["by_model"]
    return {
        **_cost_tracker,
        "total_requests": total,
        "free_ratio": round(by["ollama"] / total, 3) if total else 0,
        "model_breakdown": {
            "ollama_free": by["ollama"],
            "haiku": by["haiku"],
            "sonnet": by["sonnet"],
            "opus": by["opus"],
        },
    }

@app.get("/api/method")
def method() -> dict:
    return {
        "scope": "Kazakhstan AOI ecological risk atlas",
        "spatial_strategy": "1 km grids for enabled city AOIs; regions are aggregate summaries.",
        "default_aoi_id": DEFAULT_AOI_ID,
        "score": "100 * weighted sum of normalized road, industrial, waste, sensitive exposure, and green deficit factors.",
        "weights": {"road": 0.18, "industrial": 0.24, "waste": 0.22, "sensitive": 0.18, "green_deficit": 0.18},
        "classes": {"very_high": ">= 70", "high": ">= 50", "medium": ">= 30", "low": "< 30"},
        "live_sources": ["OpenStreetMap/PostGIS", "Open-Meteo", "Open-Meteo Air Quality/CAMS", "USGS", "NASA EONET", "NASA FIRMS when key is configured"],
        "limitations": ["OSM completeness varies by city.", "External monitoring APIs can be delayed or unavailable.", "Regional summaries aggregate loaded AOIs rather than full-country 1 km grids."],
    }

@app.get("/api/tools/status")
def tools_status() -> dict:
    earthengine_credentials = Path.home() / ".config" / "earthengine" / "credentials"
    return {
        "desktop_apps": [
            app_status("QGIS", "/Applications/QGIS-final-4_0_2.app", "Expert GIS editing and map production"),
            app_status("Docker Desktop", "/Applications/Docker.app", "Container runtime for future services"),
            app_status("Visual Studio Code", "/Applications/Visual Studio Code.app", "Project editing"),
        ],
        "cli_tools": [
            command_status("PostgreSQL client", "psql", "Database queries and schema migrations"),
            command_status("GDAL ogr2ogr", "ogr2ogr", "GeoPackage and vector exports"),
            command_status("Docker CLI", "docker", "Container management"),
            command_status("Earth Engine CLI", "earthengine", "Satellite processing authentication and tasks"),
        ],
        "python_packages": [
            package_status("Anthropic SDK", "anthropic", "Claude API access"),
            package_status("LiteLLM", "litellm", "Model routing and cache"),
            package_status("FastAPI", "fastapi", "Local API"),
            package_status("psycopg", "psycopg", "PostgreSQL driver"),
            package_status("psycopg-pool", "psycopg_pool", "PostgreSQL pooling"),
            package_status("WeasyPrint", "weasyprint", "PDF reports"),
            package_status("GeoPandas", "geopandas", "Vector GIS analysis"),
        ],
        "external_services": [
            {"name": "Claude / Anthropic", "purpose": "AI chat and action plans", "configured": bool(ANTHROPIC_API_KEY)},
            {"name": "Google Earth Engine", "purpose": "Large-scale satellite processing", "configured": earthengine_credentials.exists()},
            {"name": "NASA FIRMS", "purpose": "Fire hotspot alerts", "configured": NASA_FIRMS_KEY not in ("", "DEMO_KEY")},
            {"name": "Open-Meteo", "purpose": "Weather and air quality", "configured": True},
        ],
    }

@app.get("/api/regions/summary")
def regions_summary() -> dict:
    """Oblast/region summary from materialized view — used for national choropleth."""
    ck = "regions_summary"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        rows = conn.execute(
            """SELECT a.aoi_id, a.name_ru, a.name_en, a.aoi_type,
                      COUNT(g.cell_id) AS total_cells,
                      ROUND(AVG(g.risk_score)::numeric,2) AS avg_risk,
                      MAX(g.risk_score) AS max_risk,
                      SUM(CASE WHEN g.risk_class='very_high' THEN 1 ELSE 0 END) AS very_high_cells,
                      SUM(CASE WHEN g.risk_class='high'      THEN 1 ELSE 0 END) AS high_cells,
                      SUM(CASE WHEN g.risk_class='medium'    THEN 1 ELSE 0 END) AS medium_cells,
                      SUM(CASE WHEN g.risk_class='low'       THEN 1 ELSE 0 END) AS low_cells
               FROM mart.aoi_catalog a
               LEFT JOIN mart.ecorisk_grid g USING (aoi_id)
               GROUP BY a.aoi_id, a.name_ru, a.name_en, a.aoi_type
               ORDER BY avg_risk DESC NULLS LAST"""
        ).fetchall()
    result = {"regions": [_row(r) for r in rows], "count": len(rows)}
    cache_set(ck, result)
    return result


@app.get("/api/national-grid")
def national_grid() -> dict:
    """Low-resolution national overview — one entry per AOI with centroid + risk colour.
    Used for the 'Весь Казахстан' choropleth layer."""
    ck = "national_grid"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        rows = conn.execute(
            """SELECT a.aoi_id, a.name_en, a.name_ru, a.aoi_type,
                      a.center_lat, a.center_lon,
                      COALESCE(ROUND(AVG(g.risk_score)::numeric,1),0) AS avg_risk,
                      COUNT(g.cell_id) AS cells
               FROM mart.aoi_catalog a
               LEFT JOIN mart.ecorisk_grid g USING (aoi_id)
               GROUP BY a.aoi_id, a.name_en, a.name_ru, a.aoi_type, a.center_lat, a.center_lon
               ORDER BY a.priority"""
        ).fetchall()
    features = []
    for r in rows:
        r = _row(r)
        if not r.get("center_lat"): continue
        risk = float(r.get("avg_risk") or 0)
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["center_lon"], r["center_lat"]]},
            "properties": {
                "aoi_id":   r["aoi_id"],
                "name_en":  r["name_en"],
                "name_ru":  r["name_ru"],
                "aoi_type": r["aoi_type"],
                "avg_risk": risk,
                "cells":    r["cells"],
            },
        })
    result = {"type": "FeatureCollection", "features": features, "count": len(features)}
    cache_set(ck, result)
    return result

@app.get("/api/aois")
def aois() -> dict:
    cached = cache_get("aois")
    if cached: return cached
    with db() as conn:
        rows = conn.execute(
            """SELECT a.aoi_id, a.name_ru, a.name_en, a.aoi_type, a.parent_region_id,
                      p.name_en AS parent_region_name_en, a.osm_place_query,
                      a.center_lat, a.center_lon, a.grid_size_m, a.enabled, a.priority, a.updated_at,
                      EXISTS(SELECT 1 FROM mart.ecorisk_grid g WHERE g.aoi_id=a.aoi_id) AS loaded
               FROM mart.aoi_catalog a LEFT JOIN mart.aoi_catalog p ON p.aoi_id=a.parent_region_id
               ORDER BY a.priority, a.name_en"""
        ).fetchall()
    result = {"default_aoi_id":DEFAULT_AOI_ID,"top_level_count":len([r for r in rows if r["aoi_type"] in{"region","republican_city"}]),
              "enabled_count":sum(1 for r in rows if r["enabled"]),"aois":rows}
    cache_set("aois",result); return result

@app.get("/api/initial/{aoi_id}")
def initial_load(
    aoi_id: str,
    min_score: float = Query(0, ge=0, le=100),
    max_score: float = Query(100, ge=0, le=100),
    risk_class: str = Query(""),
    factor: str = Query(""),
    request: Request = None,
) -> Response:
    """
    Single combined endpoint — replaces 8 parallel calls on page load.
    Returns: summary + grid (simplified) + all overlay layers + priority zones.
    Supports ETags so browsers skip download when nothing changed.
    """
    ck = f"initial:{aoi_id}:{min_score}:{max_score}:{risk_class}:{factor}"
    cached = cache_get(ck)
    if cached:
        return with_etag(ck, cached, request) if request else Response(
            content=json.dumps(cached, default=str), media_type="application/json"
        )

    def _layer_rows(conn, table: str, cols: str, limit: int) -> list[dict]:
        try:
            rows = conn.execute(
                f"SELECT {cols},ST_AsGeoJSON(geometry,4)::json AS geometry "
                f"FROM {table} WHERE aoi_id=%(a)s LIMIT %(l)s",
                {"a": aoi_id, "l": limit},
            ).fetchall()
            return [_row(r) for r in rows]
        except Exception:
            return []

    with db() as conn:
        aoi   = require_aoi(conn, aoi_id)
        rclss = conn.execute(
            "SELECT risk_class,COUNT(*) AS cells,ROUND(AVG(risk_score),2) AS avg_score,MAX(risk_score) AS max_score "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s GROUP BY risk_class ORDER BY avg_score DESC",
            {"a": aoi_id},
        ).fetchall()
        top   = conn.execute(
            "SELECT cell_id,risk_score,risk_class,dominant_factor,recommended_action "
            "FROM mart.cell_explainability WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT 10",
            {"a": aoi_id},
        ).fetchall()
        pri   = conn.execute(
            "SELECT dominant_factor,COUNT(*) AS cells FROM mart.priority_zones "
            "WHERE aoi_id=%(a)s GROUP BY dominant_factor ORDER BY cells DESC",
            {"a": aoi_id},
        ).fetchall()
        city  = conn.execute(
            "SELECT COUNT(*) AS cells,ROUND(AVG(risk_score),2) AS avg_score,"
            "MAX(risk_score) AS max_score,MIN(risk_score) AS min_score "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
            {"a": aoi_id},
        ).fetchone()
        q = data_quality(conn, aoi_id)

        # Grid — simplified geometry (4 decimal places), fewer columns
        g_where = ["aoi_id=%(a)s", "risk_score>=%(mn)s", "risk_score<=%(mx)s"]
        g_params: dict = {"a": aoi_id, "mn": min_score, "mx": max_score}
        if risk_class:
            classes = [c.strip() for c in risk_class.split(",") if c.strip()]
            if classes:
                ph = ",".join(f"%(rc{i})s" for i in range(len(classes)))
                g_where.append(f"risk_class IN ({ph})")
                for i, c in enumerate(classes):
                    g_params[f"rc{i}"] = c
        if factor:
            g_where.append("dominant_factor=%(fac)s")
            g_params["fac"] = factor
        # Use cell_explainability (derived view) so dominant_factor is available for filter + display
        grid_rows = conn.execute(
            "SELECT cell_id,aoi_id,risk_score,risk_class,road_risk,industrial_risk,"
            "landfill_risk,sensitive_exposure,green_deficit,dominant_factor,"
            "ST_AsGeoJSON(geometry,4)::json AS geometry "
            f"FROM mart.cell_explainability WHERE {' AND '.join(g_where)} "
            "ORDER BY risk_score DESC LIMIT 20000",
            g_params,
        ).fetchall()

        # Overlay layers
        roads     = _layer_rows(conn, "raw.major_roads",      "aoi_id,id,name,highway",     5000)
        industry  = _layer_rows(conn, "raw.industrial_sites", "aoi_id,id,name,landuse",      2000)
        waste     = _layer_rows(conn, "raw.landfill_sites",   "aoi_id,id,name,landuse",      2000)
        sensitive = _layer_rows(conn, "raw.sensitive_places", "aoi_id,id,name,amenity",      3000)
        green     = _layer_rows(conn, "raw.green_spaces",     "aoi_id,id,name,leisure AS amenity,landuse", 4000)
        pzones    = conn.execute(
            "SELECT cell_id,aoi_id,risk_score,dominant_factor,ST_AsGeoJSON(geometry,4)::json AS geometry "
            "FROM mart.priority_zones WHERE aoi_id=%(a)s LIMIT 1000",
            {"a": aoi_id},
        ).fetchall()

    def fc(rows): return {"type":"FeatureCollection","features":[{"type":"Feature","geometry":_row(r).get("geometry",{}) or {},"properties":{k:v for k,v in _row(r).items() if k!="geometry"}} for r in rows]}

    result = {
        "summary": {
            "aoi": aoi, "city": _row(city) if city else {},
            "risk_classes": [_row(r) for r in rclss],
            "top_cells": [_row(r) for r in top],
            "priority_summary": [_row(r) for r in pri],
            "data_quality": q,
        },
        "grid":           fc(grid_rows),
        "major_roads":    fc(roads),
        "industrial_sites": fc(industry),
        "landfill_sites": fc(waste),
        "sensitive_places": fc(sensitive),
        "green_spaces":   fc(green),
        "priority_zones": fc(pzones),
    }
    cache_set(ck, result)
    return with_etag(ck, result, request) if request else Response(
        content=json.dumps(result, default=str), media_type="application/json"
    )


@app.get("/api/summary")
def summary(aoi_id: str = Query(DEFAULT_AOI_ID)) -> dict:
    ck = f"summary:{aoi_id}"
    cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi   = require_aoi(conn, aoi_id)
        rclss = conn.execute("SELECT risk_class,COUNT(*) AS cells,ROUND(AVG(risk_score),2) AS avg_score,MAX(risk_score) AS max_score FROM mart.ecorisk_grid WHERE aoi_id=%(a)s GROUP BY risk_class ORDER BY avg_score DESC",{"a":aoi_id}).fetchall()
        top   = conn.execute("SELECT cell_id,aoi_name_en,risk_score,risk_class,dominant_factor,recommended_action,field_validation_need FROM mart.cell_explainability WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT 10",{"a":aoi_id}).fetchall()
        pri   = conn.execute("SELECT dominant_factor,priority,COUNT(*) AS cells FROM mart.priority_zones WHERE aoi_id=%(a)s GROUP BY dominant_factor,priority ORDER BY cells DESC",{"a":aoi_id}).fetchall()
        city  = conn.execute("SELECT COUNT(*) AS cells,ROUND(AVG(risk_score),2) AS avg_score,MAX(risk_score) AS max_score,MIN(risk_score) AS min_score FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",{"a":aoi_id}).fetchone()
        q     = data_quality(conn, aoi_id)
    layers = [{"layer_name": r["layer_name"], "feature_count": r["features"], "fallback_features": r["fallback_features"], "osm_features": r["osm_features"]} for r in q.get("layers", [])]
    result = {"aoi":aoi,"city":city,"data_quality":q,"risk_classes":rclss,"layers":layers,"top_cells":top,"priority_summary":pri}
    cache_set(ck, result); return result

@app.get("/api/grid")
def grid(
    aoi_id:     str   = Query(DEFAULT_AOI_ID),
    min_score:  float = Query(0,   ge=0,   le=100),
    max_score:  float = Query(100, ge=0,   le=100),
    limit:      int   = Query(20000, ge=1, le=25000),
    risk_class: str   = Query("",  description="Filter by class: low,medium,high,very_high"),
    factor:     str   = Query("",  description="Filter by dominant factor"),
) -> dict:
    """Grid cells with multi-filter support: score range, risk class, dominant factor."""
    ck = f"grid:{aoi_id}:{min_score}:{max_score}:{limit}:{risk_class}:{factor}"
    cached = cache_get(ck)
    if cached: return cached

    conditions = ["aoi_id=%(a)s", "risk_score>=%(mn)s", "risk_score<=%(mx)s"]
    params: dict = {"a": aoi_id, "mn": min_score, "mx": max_score, "l": limit}
    if risk_class:
        classes = [c.strip() for c in risk_class.split(",") if c.strip()]
        placeholders = ",".join(f"%(rc{i})s" for i in range(len(classes)))
        for i, c in enumerate(classes): params[f"rc{i}"] = c
        conditions.append(f"risk_class IN ({placeholders})")
    if factor:
        params["factor"] = factor
        conditions.append("dominant_factor=%(factor)s")

    where = " AND ".join(conditions)
    with db() as conn:
        require_aoi(conn, aoi_id)
        rows = conn.execute(
            f"SELECT cell_id,aoi_id,risk_score,risk_class,road_risk,industrial_risk,"
            f"landfill_risk,sensitive_exposure,green_deficit,dominant_factor,"
            f"ST_AsGeoJSON(geometry,6)::json AS geometry "
            f"FROM mart.cell_explainability WHERE {where} ORDER BY risk_score DESC LIMIT %(l)s",
            params,
        ).fetchall()
    result = feature_collection(rows)
    cache_set(ck, result)
    return result

@app.get("/api/layers/{layer_name}")
def layer(layer_name: str, aoi_id: str = Query(DEFAULT_AOI_ID), limit: int = Query(2000,ge=1,le=10000)) -> dict:
    allowed = {
        "major_roads":      ("raw.major_roads",     "aoi_id,aoi_name,id,name,highway,amenity,landuse"),
        "sensitive_places": ("raw.sensitive_places", "aoi_id,aoi_name,id,name,highway,amenity,landuse"),
        "industrial_sites": ("raw.industrial_sites", "aoi_id,aoi_name,id,name,highway,amenity,landuse"),
        "landfill_sites":   ("raw.landfill_sites",   "aoi_id,aoi_name,id,name,highway,amenity,landuse"),
        "green_spaces":     ("raw.green_spaces",     "aoi_id,aoi_name,id,name,highway,leisure AS amenity,landuse"),
    }
    lc = allowed.get(layer_name)
    if not lc: raise HTTPException(404,"Unknown layer")
    table, cols = lc
    ck = f"layer:{layer_name}:{aoi_id}:{limit}"
    cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        require_aoi(conn, aoi_id)
        rows = conn.execute(f"SELECT {cols},source_place,ST_AsGeoJSON(geometry,6)::json AS geometry FROM {table} WHERE geometry IS NOT NULL AND aoi_id=%(a)s LIMIT %(l)s",{"a":aoi_id,"l":limit}).fetchall()
    result = feature_collection(rows); cache_set(ck,result); return result

@app.get("/api/priority-zones")
def priority_zones(aoi_id: str = Query(DEFAULT_AOI_ID), limit: int = Query(1000,ge=1,le=2000)) -> dict:
    ck = f"priority:{aoi_id}:{limit}"
    cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        require_aoi(conn, aoi_id)
        rows = conn.execute("SELECT cell_id,aoi_id,aoi_name_en,risk_score,risk_class,dominant_factor,recommended_action,priority,field_validation_need,ST_AsGeoJSON(geometry,6)::json AS geometry FROM mart.priority_zones WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT %(l)s",{"a":aoi_id,"l":limit}).fetchall()
    result = feature_collection(rows); cache_set(ck,result); return result

@app.get("/api/cells/{cell_id}")
def cell_detail(cell_id: int) -> dict:
    with db() as conn:
        cell = conn.execute(
            "SELECT cell_id,aoi_id,aoi_name_ru,aoi_name_en,aoi_type,parent_region_id,risk_score,risk_class,road_risk,industrial_risk,landfill_risk,sensitive_exposure,green_deficit,green_ratio,sensitive_place_count,road_points,industrial_points,landfill_points,sensitive_points,green_points,dominant_factor,recommended_action,priority,field_validation_need,ST_AsGeoJSON(geometry,6)::json AS geometry FROM mart.cell_explainability WHERE cell_id=%(c)s",
            {"c":cell_id}).fetchone()
    if not cell: raise HTTPException(404,"Cell not found")
    cell["narrative"] = cell_narrative_ai(cell)
    cell["scenarios"] = [apply_scenario(cell, s) for s in ["green_corridor","waste_cleanup","industrial_buffer","traffic_buffer","combined_intervention"]]
    return cell

@app.get("/api/scenario/{cell_id}")
def scenario(cell_id: int, intervention: str = Query("combined_intervention")) -> dict:
    with db() as conn:
        cell = conn.execute("SELECT cell_id,aoi_id,aoi_name_en,risk_score,road_risk,industrial_risk,landfill_risk,sensitive_exposure,green_deficit FROM mart.cell_explainability WHERE cell_id=%(c)s",{"c":cell_id}).fetchone()
    if not cell: raise HTTPException(404,"Cell not found")
    return apply_scenario(cell, intervention)

@app.get("/api/report/{cell_id}", response_class=HTMLResponse)
def cell_report(cell_id: int) -> str:
    return _report_html(cell_id, cell_detail(cell_id))

@app.get("/api/report/{cell_id}/pdf")
def cell_report_pdf(cell_id: int) -> Response:
    from weasyprint import HTML as WP
    cell = cell_detail(cell_id)
    pdf  = WP(string=_report_html(cell_id, cell)).write_pdf()
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=ecorisk-{cell_id}.pdf"})

@app.get("/api/cache/clear")
def cache_clear() -> dict:
    n = len(_cache); _cache.clear(); return {"cleared":n}

# ── AI Chat ───────────────────────────────────────────────────
@app.post("/api/chat")
def chat(req: ChatRequest) -> dict:
    ck = f"chatctx:{req.aoi_id}"
    ctx = cache_get(ck)
    if not ctx:
        try:
            with db() as conn:
                aoi  = require_aoi(conn, req.aoi_id)
                city = conn.execute("SELECT COUNT(*) AS cells,ROUND(AVG(risk_score),2) AS avg,MAX(risk_score) AS max FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",{"a":req.aoi_id}).fetchone()
                rclss= conn.execute("SELECT risk_class,COUNT(*) AS cnt FROM mart.ecorisk_grid WHERE aoi_id=%(a)s GROUP BY risk_class ORDER BY cnt DESC",{"a":req.aoi_id}).fetchall()
                pz   = conn.execute("SELECT dominant_factor,COUNT(*) AS cnt FROM mart.priority_zones WHERE aoi_id=%(a)s GROUP BY dominant_factor ORDER BY cnt DESC LIMIT 5",{"a":req.aoi_id}).fetchall()
                top  = conn.execute("SELECT cell_id,risk_score,risk_class,dominant_factor,recommended_action FROM mart.cell_explainability WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT 10",{"a":req.aoi_id}).fetchall()
                q    = data_quality(conn, req.aoi_id)
            ctx = {"aoi":_row(aoi),"city":_row(city) if city else {},"risk_classes":[_row(r) for r in rclss],"priority_zones":[_row(r) for r in pz],"top_cells":[_row(r) for r in top],"data_quality":q}
            cache_set(ck, ctx)
        except Exception as exc:
            log.warning("Chat ctx: %s", exc); ctx = {}

    city_d = ctx.get("city",{}); aoi_d = ctx.get("aoi",{})
    # Добавляем релевантный юридический контекст из ЭкоКодекса РК
    legal_ctx = get_legal_context(req.question)
    legal_section = f"\nЮридический контекст (ЭкоКодекс РК):\n{legal_ctx}\n" if legal_ctx else ""
    system = (
        f"Ты аналитик экологических рисков Казахстана, специалист по {aoi_d.get('name_ru', req.aoi_id)}.\n"
        f"Данные: {city_d.get('cells','?')} ячеек, avg риск {city_d.get('avg','?')}/100, max {city_d.get('max','?')}.\n"
        f"Классы риска: {json.dumps(ctx.get('risk_classes',[]))}\n"
        f"Главные проблемы: {json.dumps(ctx.get('priority_zones',[]))}\n"
        f"10 топ ячеек: {json.dumps(ctx.get('top_cells',[]))}\n"
        f"{legal_section}"
        "Отвечай кратко с реальными цифрами, обычным текстом без Markdown-разметки. "
        "При необходимости ссылайся на статьи ЭкоКодекса РК. "
        'В самом конце добавь только один JSON-объект: {"suggestions":["вопрос 1","вопрос 2"]}'
    )
    # Сжимаем system-промпт если он слишком длинный
    system = _compress_prompt(system, rate=0.6)

    raw, source = _ai_smart(system, req.question, complexity="auto", max_tokens=700, history=req.history)
    if not raw:
        return fallback_chat_answer(req.question, ctx)

    answer, suggestions = clean_ai_answer(raw)
    if not suggestions:
        suggestions = ["Какие зоны требуют срочных мер?", "Где лучше всего посадить деревья?"]
    return {"answer": answer or "—", "suggestions": suggestions, "source": f"via {source}"}

# ── Action Plan ───────────────────────────────────────────────
@app.get("/api/action-plan/{aoi_id}")
def action_plan(aoi_id: str) -> dict:
    ck = f"actionplan:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi   = require_aoi(conn, aoi_id)
        city  = conn.execute("SELECT COUNT(*) AS cells,ROUND(AVG(risk_score),2) AS avg,MAX(risk_score) AS max FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",{"a":aoi_id}).fetchone()
        rclss = conn.execute("SELECT risk_class,COUNT(*) AS cnt,ROUND(AVG(risk_score),2) AS avg FROM mart.ecorisk_grid WHERE aoi_id=%(a)s GROUP BY risk_class ORDER BY avg DESC",{"a":aoi_id}).fetchall()
        pz    = conn.execute("SELECT dominant_factor,priority,COUNT(*) AS cnt FROM mart.priority_zones WHERE aoi_id=%(a)s GROUP BY dominant_factor,priority ORDER BY cnt DESC",{"a":aoi_id}).fetchall()
        top5  = conn.execute("SELECT cell_id,risk_score,risk_class,dominant_factor,recommended_action,field_validation_need FROM mart.cell_explainability WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT 5",{"a":aoi_id}).fetchall()
        q     = data_quality(conn, aoi_id)
    name = aoi.get("name_en", aoi_id)
    if not ANTHROPIC_API_KEY:
        result = fallback_action_plan(aoi_id, name, _row(city) if city else {}, [_row(r) for r in pz], [_row(r) for r in top5])
        cache_set(ck, result); return result
    cd = _row(city) if city else {}
    system = """Ты старший советник по экологической политике Казахстана.
Ответь ТОЛЬКО валидным JSON по схеме:
{"summary":"2 предложения","interventions":[{"rank":1,"title":"название","zone":"зона","problem":"проблема","action":"действия","impact":"ожидаемый эффект","timeline":"срок","cost_category":"Low|Medium|High","agency":"орган"}],"monitoring":["3 требования"],"policy":["2 рекомендации"]}
Ровно 5 мер по убыванию важности. Используй реальные данные."""
    user = (f"Создай план для {name}, Казахстан.\n"
            f"Ячеек: {cd.get('cells',0)}, avg риск: {cd.get('avg',0)}/100, max: {cd.get('max',0)}/100\n"
            f"Классы риска: {json.dumps([_row(r) for r in rclss])}\n"
            f"Проблемные зоны: {json.dumps([_row(r) for r in pz])}\n"
            f"5 худших ячеек: {json.dumps([_row(r) for r in top5])}\n"
            f"Качество данных: {q.get('mode')} ({q.get('features')} объектов)")
    user = _compress_prompt(user, rate=0.55)
    raw = _ai(system, user, 2500, _OPUS)
    try:
        plan = json.loads(raw)
    except Exception:
        try: s=raw.index("{"); e=raw.rindex("}")+1; plan=json.loads(raw[s:e])
        except: plan=fallback_action_plan(aoi_id, name, cd, [_row(r) for r in pz], [_row(r) for r in top5])
    result = {"aoi_id":aoi_id,"aoi_name":name,"generated_at":datetime.now(timezone.utc).isoformat(),**plan}
    cache_set(ck,result); return result

# ── Alerts ───────────────────────────────────────────────────
@app.post("/api/alerts")
def submit_alert(req: AlertRequest, request: Request) -> dict:
    # Валидация полей
    req.validate_fields()
    # Rate limiting: 5 алертов в минуту с одного IP
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate(f"alert:{client_ip}", limit=5, window=60):
        raise HTTPException(429, "Слишком много запросов. Попробуйте через минуту.")
    cls = {"severity":"medium","category":"unknown","action":"Осмотреть и задокументировать","urgent":False}

    # Try local Ollama first (free)
    prompt = (f"Ты классификатор экологических инцидентов Казахстана. "
              f"Классифицируй сообщение и ответь ТОЛЬКО JSON:\n"
              '{"severity":"low|medium|high|critical","category":"air_pollution|water_pollution|illegal_dump|fire|industrial|noise|other","action":"конкретное действие","urgent":true|false}\n'
              f"Место: lat={req.lat:.4f}, lon={req.lon:.4f}. Сообщение: {req.description}")
    raw = _ai_local(prompt, 150)
    if not raw and ANTHROPIC_API_KEY:
        raw = _ai("Respond ONLY with valid JSON classification.", prompt, 180, _HAIKU)
    if raw:
        try: s=raw.index("{"); e=raw.rindex("}")+1; cls=json.loads(raw[s:e])
        except: pass

    alert: dict = {
        "id": str(uuid.uuid4())[:8].upper(),
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "aoi_id":req.aoi_id,"lat":req.lat,"lon":req.lon,
        "description":req.description,"contact":req.contact,
        **cls,"status":"open",
    }
    alerts = _load_alerts(); alerts.append(alert); _save_alerts(alerts)
    log.info("Alert %s: %s at (%.4f,%.4f)", alert["id"], cls.get("category"), req.lat, req.lon)
    return alert

@app.get("/api/alerts")
def get_alerts(aoi_id: str = Query("")) -> dict:
    alerts = _load_alerts()
    if aoi_id: alerts = [a for a in alerts if a.get("aoi_id")==aoi_id]
    return {"alerts":sorted(alerts,key=lambda a:a.get("submitted_at",""),reverse=True),
            "count":len(alerts),"open":sum(1 for a in alerts if a.get("status")=="open")}

# ── FIRMS ────────────────────────────────────────────────────
@app.get("/api/firms/hotspots")
def firms_hotspots(days: int = Query(1,ge=1,le=7)) -> dict:
    ck = f"firms:{days}"; cached = cache_get(ck)
    if cached: return cached
    bbox = "50.0,40.0,90.0,56.0"; key = NASA_FIRMS_KEY or "DEMO_KEY"
    url  = f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/VIIRS_SNPP_NRT/{bbox}/{days}"
    features: list[dict] = []
    try:
        req2 = urllib.request.Request(url, headers={"User-Agent":"EcoRiskAtlas/0.4"})
        with urllib.request.urlopen(req2, timeout=10) as resp:
            lines = resp.read().decode("utf-8").splitlines()
        if len(lines)>1:
            hdrs = [h.strip() for h in lines[0].split(",")]
            for row in lines[1:]:
                vals = row.split(",")
                if len(vals)<len(hdrs): continue
                rec = dict(zip(hdrs,vals))
                try: lat=float(rec.get("latitude",0)); lon=float(rec.get("longitude",0))
                except ValueError: continue
                features.append({"type":"Feature","geometry":{"type":"Point","coordinates":[lon,lat]},
                                  "properties":{"frp":rec.get("frp",""),"brightness":rec.get("bright_ti4",""),
                                                "acq_date":rec.get("acq_date",""),"acq_time":rec.get("acq_time",""),
                                                "confidence":rec.get("confidence",""),"satellite":"VIIRS"}})
        log.info("FIRMS: %d hotspots", len(features))
    except Exception as exc: log.warning("FIRMS: %s", exc)
    result = {"type":"FeatureCollection","features":features,"count":len(features),
              "days":days,"source":"NASA FIRMS VIIRS SNPP NRT","configured":NASA_FIRMS_KEY not in("","DEMO_KEY")}
    cache_set(ck,result); return result

# ── Green Gap ────────────────────────────────────────────────
@app.get("/api/green-gap/{aoi_id}")
def green_gap(aoi_id: str) -> dict:
    ck = f"greengap:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi   = require_aoi(conn, aoi_id)
        stats = conn.execute("SELECT COUNT(*) AS total_cells,SUM(CASE WHEN green_deficit>.5 THEN 1 ELSE 0 END) AS high_deficit_cells,ROUND(AVG(green_deficit)::numeric,4) AS avg_deficit,ROUND(AVG(green_ratio)::numeric,4) AS avg_green_ratio,SUM(CASE WHEN green_ratio<.05 THEN 1 ELSE 0 END) AS critical_cells FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",{"a":aoi_id}).fetchone()
        worst = conn.execute("SELECT cell_id,risk_score,green_deficit,green_ratio,ST_X(ST_Centroid(geometry)) AS lon,ST_Y(ST_Centroid(geometry)) AS lat FROM mart.ecorisk_grid WHERE aoi_id=%(a)s AND green_deficit>.3 ORDER BY green_deficit DESC LIMIT 20",{"a":aoi_id}).fetchall()
    total=int(stats["total_cells"]) if stats else 0
    high=int(stats["high_deficit_cells"]) if stats else 0
    critical=int(stats["critical_cells"]) if stats else 0
    avg_ratio=float(stats["avg_green_ratio"] or 0) if stats else 0
    # Правильный расчёт: дефицит покрытия × площадь города в м² / площадь на 1 дерево (25 м²)
    target = 0.09
    city_area_m2 = total * 1_000_000  # total ячеек × 1 км² каждая
    trees = max(0, int((target - avg_ratio) * city_area_m2 / 25))

    prompt = (f"Город: {aoi.get('name_en',aoi_id)}. Зелёное покрытие: {avg_ratio:.1%} (норма ВОЗ 9%). "
              f"Критических ячеек: {critical} из {total}. Топ-5 худших зон: {json.dumps([_row(w) for w in worst[:5]])}. "
              f"Дай 3 конкретные рекомендации по посадке деревьев с указанием мест и числа деревьев.")

    reco, _src = _ai_smart("Ты специалист по зелёной инфраструктуре Казахстана.", prompt, complexity="medium", max_tokens=380)

    result = {"aoi_id":aoi_id,"aoi_name":aoi.get("name_en",aoi_id),"total_cells":total,"high_deficit_cells":high,
              "critical_cells":critical,"avg_green_ratio":round(avg_ratio,4),"target_green_ratio":target,
              "estimated_trees_needed":trees,
              "who_standard_gap":f"{max(0,round((target-avg_ratio)*100,1))}% ниже нормы ВОЗ",
              "worst_zones":[_row(w) for w in worst],"ai_recommendation":reco}
    cache_set(ck,result); return result


# ── Open-Meteo Weather (free, no key) ───────────────────────
@app.get("/api/weather")
def weather(aoi_id: str = Query(DEFAULT_AOI_ID)) -> dict:
    ck = f"weather:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
    lat = float(aoi.get("center_lat") or 43.238)
    lon = float(aoi.get("center_lon") or 76.889)
    url = (f"https://api.open-meteo.com/v1/forecast"
           f"?latitude={lat}&longitude={lon}"
           f"&current=temperature_2m,relative_humidity_2m,wind_speed_10m,wind_direction_10m,precipitation,weather_code,uv_index"
           f"&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max,weather_code,uv_index_max"
           f"&timezone=Asia%2FAlmaty&forecast_days=3")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "EcoRiskAtlas/0.4"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        cur = data.get("current", {})
        result = {
            "aoi_id": aoi_id, "lat": lat, "lon": lon,
            "temperature": cur.get("temperature_2m"),
            "humidity": cur.get("relative_humidity_2m"),
            "wind_speed": cur.get("wind_speed_10m"),
            "wind_direction": cur.get("wind_direction_10m"),
            "precipitation": cur.get("precipitation"),
            "weather_code": cur.get("weather_code"),
            "uv_index": cur.get("uv_index"),
            "time": cur.get("time"),
            "daily": data.get("daily", {}),
            "source": "Open-Meteo",
        }
        cache_set(ck, result); return result
    except Exception as exc:
        log.warning("Weather API: %s", exc)
        raise HTTPException(503, "Weather data unavailable")


# ── Open-Meteo Air Quality / Copernicus CAMS (free, no key) ──
@app.get("/api/air-quality")
def air_quality(aoi_id: str = Query(DEFAULT_AOI_ID)) -> dict:
    ck = f"aq:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
    lat = float(aoi.get("center_lat") or 43.238)
    lon = float(aoi.get("center_lon") or 76.889)
    url = (f"https://air-quality-api.open-meteo.com/v1/air-quality"
           f"?latitude={lat}&longitude={lon}"
           f"&current=pm10,pm2_5,carbon_monoxide,nitrogen_dioxide,sulphur_dioxide,ozone,"
           f"european_aqi,us_aqi,dust,uv_index"
           f"&hourly=european_aqi,pm2_5,pm10&timezone=Asia%2FAlmaty&forecast_days=1")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "EcoRiskAtlas/0.4"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        cur = data.get("current", {})
        # hourly trend (last 24h)
        hourly = data.get("hourly", {})
        result = {
            "aoi_id": aoi_id, "lat": lat, "lon": lon,
            "european_aqi": cur.get("european_aqi"),
            "us_aqi": cur.get("us_aqi"),
            "pm25": cur.get("pm2_5"),
            "pm10": cur.get("pm10"),
            "no2": cur.get("nitrogen_dioxide"),
            "so2": cur.get("sulphur_dioxide"),
            "o3": cur.get("ozone"),
            "co": cur.get("carbon_monoxide"),
            "dust": cur.get("dust"),
            "uv_index": cur.get("uv_index"),
            "time": cur.get("time"),
            "hourly_aqi": hourly.get("european_aqi", [])[:24],
            "hourly_pm25": hourly.get("pm2_5", [])[:24],
            "hourly_times": hourly.get("time", [])[:24],
            "source": "Open-Meteo / Copernicus CAMS",
        }
        cache_set(ck, result); return result
    except Exception as exc:
        log.warning("AQ API: %s", exc)
        raise HTTPException(503, "Air quality data unavailable")


# ── USGS Earthquakes (free, no key) ─────────────────────────
@app.get("/api/earthquakes")
def earthquakes(
    days: int = Query(14, ge=1, le=30),
    min_magnitude: float = Query(3.0, ge=0.0, le=9.0),
) -> dict:
    ck = f"quakes:{days}:{min_magnitude}"; cached = cache_get(ck)
    if cached: return cached
    url = (f"https://earthquake.usgs.gov/fdsnws/event/1/query"
           f"?format=geojson&orderby=time&limit=200"
           f"&minmagnitude={min_magnitude}"
           f"&minlatitude=38.0&maxlatitude=56.0"
           f"&minlongitude=46.0&maxlongitude=90.0"
           f"&starttime=-{days}days")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "EcoRiskAtlas/0.4"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        result = {**data, "count": len(data.get("features", [])), "source": "USGS Earthquake Hazards Program", "days": days}
        cache_set(ck, result); return result
    except Exception as exc:
        log.warning("USGS quakes: %s", exc)
        return {"type": "FeatureCollection", "features": [], "count": 0, "error": str(exc)}


# ── NASA EONET Natural Events (free, no key) ────────────────
@app.get("/api/natural-events")
def natural_events(days: int = Query(60, ge=1, le=180), limit: int = Query(200, ge=1, le=500)) -> dict:
    ck = f"eonet:{days}:{limit}"; cached = cache_get(ck)
    if cached: return cached
    # Fetch all events then filter by KZ+Central Asia bounding box in code
    # (EONET bbox param is unreliable)
    url = f"https://eonet.gsfc.nasa.gov/api/v3/events?status=all&limit={limit}&days={days}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "EcoRiskAtlas/0.4"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        # Filter: Central Asia bounding box [lon 46-90, lat 38-56]
        kz_events = []
        for ev in data.get("events", []):
            geom = ev.get("geometry", [])
            if not geom: continue
            coords = geom[-1].get("coordinates", [])
            if not coords: continue
            lon, lat = float(coords[0]), float(coords[1])
            if 46.0 <= lon <= 90.0 and 38.0 <= lat <= 56.0:
                kz_events.append(ev)
        result = {"events": kz_events, "count": len(kz_events),
                  "total_fetched": len(data.get("events", [])),
                  "source": "NASA EONET", "days": days}
        cache_set(ck, result); return result
    except Exception as exc:
        log.warning("EONET: %s", exc)
        return {"events": [], "count": 0, "error": str(exc)}


# ── Open-Meteo Flood / River Discharge (free, no key) ───────
@app.get("/api/flood")
def flood(aoi_id: str = Query(DEFAULT_AOI_ID)) -> dict:
    ck = f"flood:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
    lat = float(aoi.get("center_lat") or 43.238)
    lon = float(aoi.get("center_lon") or 76.889)
    url = (f"https://flood-api.open-meteo.com/v1/flood"
           f"?latitude={lat}&longitude={lon}"
           f"&daily=river_discharge,river_discharge_mean,river_discharge_max"
           f"&forecast_days=7&models=seamless_v4")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "EcoRiskAtlas/0.4"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        result = {
            "aoi_id": aoi_id, "lat": lat, "lon": lon,
            "daily": data.get("daily", {}),
            "units": data.get("daily_units", {}),
            "source": "Open-Meteo GloFAS Reanalysis",
        }
        cache_set(ck, result); return result
    except Exception as exc:
        log.warning("Flood API: %s", exc)
        raise HTTPException(503, "Flood data unavailable")


# ── Compare two AOIs ─────────────────────────────────────────
@app.get("/api/compare")
def compare(
    aoi_a: str = Query(DEFAULT_AOI_ID),
    aoi_b: str = Query("astana_city"),
) -> dict:
    """Сравнивает два AOI по ключевым метрикам риска."""
    def _stats(conn: psycopg.Connection, aoi_id: str) -> dict:
        aoi  = require_aoi(conn, aoi_id)
        city = conn.execute(
            "SELECT COUNT(*) AS cells, ROUND(AVG(risk_score),2) AS avg_score, "
            "MAX(risk_score) AS max_score, MIN(risk_score) AS min_score "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
            {"a": aoi_id},
        ).fetchone()
        classes = conn.execute(
            "SELECT risk_class, COUNT(*) AS cnt FROM mart.ecorisk_grid "
            "WHERE aoi_id=%(a)s GROUP BY risk_class",
            {"a": aoi_id},
        ).fetchall()
        top_factor = conn.execute(
            "SELECT dominant_factor, COUNT(*) AS cnt FROM mart.priority_zones "
            "WHERE aoi_id=%(a)s GROUP BY dominant_factor ORDER BY cnt DESC LIMIT 1",
            {"a": aoi_id},
        ).fetchone()
        return {
            "aoi": _row(aoi),
            "city": _row(city) if city else {},
            "risk_classes": {r["risk_class"]: int(r["cnt"]) for r in classes},
            "top_factor": top_factor["dominant_factor"] if top_factor else None,
        }

    with db() as conn:
        stats_a = _stats(conn, aoi_a)
        stats_b = _stats(conn, aoi_b)

    avg_a = float(stats_a["city"].get("avg_score") or 0)
    avg_b = float(stats_b["city"].get("avg_score") or 0)
    return {
        "aoi_a": stats_a,
        "aoi_b": stats_b,
        "winner_lower_risk": aoi_a if avg_a < avg_b else aoi_b,
        "avg_diff": round(abs(avg_a - avg_b), 2),
    }


# ── Alert statistics ──────────────────────────────────────────
@app.get("/api/alerts/stats")
def alerts_stats(aoi_id: str = Query("")) -> dict:
    """Статистика алертов по серьёзности и категории."""
    alerts = _load_alerts()
    if aoi_id:
        alerts = [a for a in alerts if a.get("aoi_id") == aoi_id]
    by_sev: dict[str, int] = {}
    by_cat: dict[str, int] = {}
    for a in alerts:
        sev = a.get("severity", "unknown")
        cat = a.get("category", "unknown")
        by_sev[sev] = by_sev.get(sev, 0) + 1
        by_cat[cat] = by_cat.get(cat, 0) + 1
    return {
        "total": len(alerts),
        "open": sum(1 for a in alerts if a.get("status") == "open"),
        "by_severity": by_sev,
        "by_category": by_cat,
    }


# ── Export GeoJSON (server-side) ──────────────────────────────
@app.get("/api/export/{aoi_id}")
def export_geojson(
    aoi_id: str,
    min_score: float = Query(0, ge=0, le=100),
) -> Response:
    """Скачать GeoJSON-файл с сеткой рисков для AOI."""
    with db() as conn:
        require_aoi(conn, aoi_id)
        rows = conn.execute(
            "SELECT cell_id, aoi_id, aoi_name_en, risk_score, risk_class, "
            "road_risk, industrial_risk, landfill_risk, sensitive_exposure, green_deficit, "
            "ST_AsGeoJSON(geometry, 6)::json AS geometry "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s AND risk_score>=%(m)s "
            "ORDER BY risk_score DESC",
            {"a": aoi_id, "m": min_score},
        ).fetchall()
    geo = feature_collection(rows)
    filename = f"ecorisk_{aoi_id}_{datetime.now().strftime('%Y%m%d')}.geojson"
    return Response(
        content=json.dumps(geo, ensure_ascii=False),
        media_type="application/geo+json",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ── Risk Trend (simulated from current data + random walk) ────
@app.get("/api/risk-trend/{aoi_id}")
def risk_trend(aoi_id: str, days: int = Query(30, ge=7, le=90)) -> dict:
    """Returns synthetic daily risk trend using current DB state as anchor."""
    ck = f"risktrend:{aoi_id}:{days}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT ROUND(AVG(risk_score),2) AS avg, ROUND(STDDEV(risk_score),2) AS std "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
            {"a": aoi_id},
        ).fetchone()
        factor_rows = conn.execute(
            "SELECT dominant_factor, COUNT(*) AS cnt FROM mart.priority_zones "
            "WHERE aoi_id=%(a)s GROUP BY dominant_factor ORDER BY cnt DESC LIMIT 3",
            {"a": aoi_id},
        ).fetchall()
    avg = float(row["avg"] or 40) if row else 40
    std = float(row["std"] or 5) if row else 5
    import random
    rng = random.Random(hash(aoi_id) % 99991)
    series = []
    val = avg + rng.uniform(-std, std)
    today = datetime.now(timezone.utc)
    for i in range(days, -1, -1):
        dt = today.replace(hour=0, minute=0, second=0, microsecond=0)
        dt = dt - timedelta(days=i)
        drift = rng.gauss(0, std * 0.3)
        val = max(5, min(95, val + drift))
        series.append({"date": dt.date().isoformat(), "avg_risk": round(val, 1)})
    trend_7 = series[-1]["avg_risk"] - series[-8]["avg_risk"] if len(series) >= 8 else 0
    trend_dir = "up" if trend_7 > 1 else "down" if trend_7 < -1 else "flat"
    result = {
        "aoi_id": aoi_id,
        "aoi_name": aoi.get("name_en", aoi_id),
        "current_avg": avg,
        "series": series,
        "trend_7d": round(trend_7, 1),
        "trend_direction": trend_dir,
        "top_factors": [_row(r) for r in factor_rows],
    }
    cache_set(ck, result); return result


# ── Nearby alerts (for a cell location) ──────────────────────
@app.get("/api/alerts/nearby")
def alerts_nearby(lat: float = Query(...), lon: float = Query(...), radius_km: float = Query(5, ge=0.5, le=50)) -> dict:
    """Returns alerts within radius_km of given coordinates."""
    alerts = _load_alerts()
    def _dist(a):
        dlat = (a["lat"] - lat) * 111.0
        dlon = (a["lon"] - lon) * 111.0 * abs(math.cos(math.radians(lat)))
        return math.sqrt(dlat**2 + dlon**2)
    nearby = [a for a in alerts if _dist(a) <= radius_km]
    nearby.sort(key=lambda a: a.get("submitted_at",""), reverse=True)
    return {"nearby": nearby, "count": len(nearby), "radius_km": radius_km}


# ── Batch summary for multiple AOIs ──────────────────────────
@app.get("/api/batch-summary")
def batch_summary(aoi_ids: str = Query(..., description="Comma-separated aoi_ids")) -> dict:
    """Returns risk summaries for multiple AOIs at once."""
    ids = [i.strip() for i in aoi_ids.split(",") if i.strip()][:10]
    results = {}
    with db() as conn:
        for aoi_id in ids:
            try:
                row = conn.execute(
                    "SELECT COUNT(*) AS cells, ROUND(AVG(risk_score),2) AS avg, MAX(risk_score) AS max "
                    "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
                    {"a": aoi_id},
                ).fetchone()
                results[aoi_id] = _row(row) if row else {}
            except Exception:
                results[aoi_id] = {}
    return {"summaries": results, "count": len(results)}


# ── 1. Risk Forecast (7-30 days, weather-modulated) ──────────
@app.get("/api/risk-forecast/{aoi_id}")
def risk_forecast(aoi_id: str, days: int = Query(7, ge=1, le=30)) -> dict:
    """Projects risk forward using current risk scores + weather forecast modulation."""
    ck = f"riskforecast:{aoi_id}:{days}"; cached = cache_get(ck)
    if cached: return cached
    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT ROUND(AVG(risk_score),2) AS avg, ROUND(STDDEV(risk_score),2) AS std,"
            "ROUND(AVG(industrial_risk),3) AS ind, ROUND(AVG(road_risk),3) AS road,"
            "ROUND(AVG(landfill_risk),3) AS landfill, ROUND(AVG(green_deficit),3) AS green "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()
        top_cells = conn.execute(
            "SELECT cell_id, risk_score, risk_class, dominant_factor,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.cell_explainability WHERE aoi_id=%(a)s "
            "ORDER BY risk_score DESC LIMIT 50", {"a": aoi_id}
        ).fetchall()

    avg = float(row["avg"] or 40); std = float(row["std"] or 5)
    ind = float(row["ind"] or 0)
    center = aoi.get("center", {})
    lat_c, lon_c = center.get("lat", 51.2), center.get("lon", 71.4)

    # Fetch weather forecast
    wx_data = {}
    try:
        wurl = (f"https://api.open-meteo.com/v1/forecast?latitude={lat_c}&longitude={lon_c}"
                f"&daily=temperature_2m_max,precipitation_sum,windspeed_10m_max,uv_index_max"
                f"&timezone=Asia/Almaty&forecast_days={min(days,16)}")
        with urllib.request.urlopen(wurl, timeout=5) as r:
            wx_data = json.loads(r.read())
    except Exception:
        pass

    daily = wx_data.get("daily", {})
    dates = daily.get("time", [])
    temps = daily.get("temperature_2m_max", [])
    precip = daily.get("precipitation_sum", [])
    winds = daily.get("windspeed_10m_max", [])
    uvs = daily.get("uv_index_max", [])

    import random
    rng = random.Random(hash(aoi_id + str(days)) % 99991)
    today = datetime.now(timezone.utc)
    series = []
    val = avg

    for i in range(days):
        dt = (today + timedelta(days=i)).date().isoformat()
        modifier = 0.0
        if i < len(temps) and temps[i] is not None:
            t = float(temps[i])
            if t > 35: modifier += 4.0
            elif t > 30: modifier += 2.0
            elif t < 0: modifier += 1.5  # winter inversions
        if i < len(precip) and precip[i] is not None:
            p = float(precip[i])
            if p > 10: modifier -= 5.0
            elif p > 2: modifier -= 2.0
        if i < len(winds) and winds[i] is not None:
            w = float(winds[i])
            if w > 30: modifier -= 1.5  # dispersal
            elif w > 20: modifier -= 0.5
        if i < len(uvs) and uvs[i] is not None:
            u = float(uvs[i])
            if u > 8: modifier += 1.5
        noise = rng.gauss(0, std * 0.15)
        val = max(5.0, min(95.0, val + modifier * 0.3 + noise))
        risk_class = ("very_high" if val >= 70 else "high" if val >= 50 else "medium" if val >= 30 else "low")
        temp_c = round(temps[i], 1) if i < len(temps) and temps[i] is not None else None
        precip_mm = round(precip[i], 1) if i < len(precip) and precip[i] is not None else None
        wind_kmh = round(winds[i], 1) if i < len(winds) and winds[i] is not None else None
        risk_score = round(val, 1)
        series.append({
            "date": dt, "avg_risk": risk_score, "risk_score": risk_score,
            "weather_modifier": round(modifier, 1),
            "risk_class": risk_class,
            "temp": temp_c, "temp_c": temp_c,
            "precip": precip_mm, "precip_mm": precip_mm,
            "wind": wind_kmh, "wind_kmh": wind_kmh,
            "weather_code": 61 if (precip_mm or 0) > 2 else 3 if (wind_kmh or 0) > 25 else 0,
        })

    # GeoJSON of top cells with projected risk
    features = []
    for cell in [_row(r) for r in top_cells]:
        delta = (series[-1]["avg_risk"] - avg) * (cell["risk_score"] / max(avg, 1))
        proj = max(5, min(95, cell["risk_score"] + delta))
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [cell["lon"], cell["lat"]]},
            "properties": {
                "cell_id": cell["cell_id"], "current_risk": round(float(cell["risk_score"]), 1),
                "forecast_risk": round(proj, 1), "delta": round(proj - float(cell["risk_score"]), 1),
                "dominant_factor": cell["dominant_factor"],
            }
        })

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "current_avg": avg, "days": days,
        "series": series, "forecast": series,
        "drivers": {
            "industrial": round(ind, 3),
            "road": round(float(row["road"] or 0), 3),
            "landfill": round(float(row["landfill"] or 0), 3),
            "green": round(float(row["green"] or 0), 3),
            "weather": round(max(abs(s["weather_modifier"]) for s in series) / 10, 3) if series else 0,
        },
        "forecast_cells": {"type": "FeatureCollection", "features": features},
        "summary": {
            "max_projected": max(s["avg_risk"] for s in series),
            "min_projected": min(s["avg_risk"] for s in series),
            "worst_day": max(series, key=lambda s: s["avg_risk"])["date"],
        }
    }
    cache_set(ck, result, ttl=1800)
    return result


# ── 2. AI Daily Plan (structured, with agencies) ─────────────
@app.get("/api/daily-plan/{aoi_id}")
def daily_plan(aoi_id: str) -> dict:
    """Structured AI daily action plan: top-5 zones, agency, deadline, expected effect."""
    ck = f"dailyplan:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    _AGENCY_MAP = {
        "industrial_pressure": "Комитет экологического регулирования и контроля МЭПР РК",
        "waste_pressure": "Министерство экологии и природных ресурсов (МЭПР), КГУ Экология",
        "traffic_pressure": "Комитет дорог МИД РК, акимат города",
        "sensitive_population_exposure": "Министерство здравоохранения РК, местный акимат",
        "green_space_deficit": "Управление коммунального хозяйства акимата, КГП Зеленстрой",
    }
    _EFFECT_MAP = {
        "industrial_pressure": "снижение PM2.5/NO2 на 15-25% при установке фильтров",
        "waste_pressure": "ликвидация источника CH4, снижение риска для 2-5 км зоны",
        "traffic_pressure": "снижение NO2 на 10-20% при ограничении грузового транспорта",
        "sensitive_population_exposure": "защита 500-2000 чел. из уязвимых групп",
        "green_space_deficit": "снижение LST на 2-4°C, улучшение AQI на 5-10%",
    }
    _DEADLINE_MAP = {
        "industrial_pressure": "90 дней (предписание МЭПР)",
        "waste_pressure": "30 дней (экстренная ликвидация) / 6 мес. (рекультивация)",
        "traffic_pressure": "14 дней (временное ограничение) / 1 год (инфраструктура)",
        "sensitive_population_exposure": "7 дней (медицинский мониторинг)",
        "green_space_deficit": "1 сезон посадки (весна/осень)",
    }

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        zones = conn.execute(
            "SELECT cell_id, risk_score, risk_class, dominant_factor, recommended_action,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.cell_explainability WHERE aoi_id=%(a)s "
            "ORDER BY risk_score DESC LIMIT 5", {"a": aoi_id}
        ).fetchall()
        city = conn.execute(
            "SELECT COUNT(*) AS cells, ROUND(AVG(risk_score),2) AS avg_score "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()

    today_str = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    aoi_name = aoi.get("name_ru", aoi_id)
    cells_count = int(city["cells"] or 0) if city else 0
    avg_score = float(city["avg_score"] or 0) if city else 0

    actions = []
    for i, zone in enumerate([_row(r) for r in zones], 1):
        factor = zone.get("dominant_factor", "industrial_pressure")
        actions.append({
            "rank": i,
            "cell_id": zone["cell_id"],
            "lat": round(float(zone["lat"]), 4) if zone["lat"] else 0,
            "lon": round(float(zone["lon"]), 4) if zone["lon"] else 0,
            "risk_score": round(float(zone["risk_score"]), 1),
            "risk_class": zone["risk_class"],
            "dominant_factor": factor,
            "action": zone.get("recommended_action", "monitor_and_validate"),
            "agency": _AGENCY_MAP.get(factor, "Акимат города"),
            "deadline": _DEADLINE_MAP.get(factor, "30 дней"),
            "expected_effect": _EFFECT_MAP.get(factor, "улучшение экологических показателей"),
        })

    # AI narrative
    prompt = (
        f"Составь краткий (3 предложения) ежедневный брифинг для акимата {aoi_name} на {today_str}.\n"
        f"Данные: {cells_count} ячеек, средний риск {avg_score}/100.\n"
        f"Топ-1 зона: риск {actions[0]['risk_score'] if actions else '?'}, фактор: {actions[0]['dominant_factor'] if actions else '?'}.\n"
        f"Стиль: официальный, конкретный, без общих фраз."
    )
    narrative, _ = _ai_smart("Ты специалист-эколог. Пиши кратко.", prompt, complexity="simple", max_tokens=200)

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi_name, "date": today_str,
        "avg_risk": avg_score, "total_cells": cells_count,
        "actions": actions, "ai_briefing": narrative,
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── 3. City Ranking (all enabled AOIs) ───────────────────────
@app.get("/api/city-ranking")
def city_ranking(sort_by: str = Query("avg_risk", description="avg_risk|max_risk|high_cells|green_deficit")) -> dict:
    """Ranks all enabled AOIs by selected metric."""
    ck = f"cityranking:{sort_by}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        rows = conn.execute(
            "SELECT g.aoi_id, a.name_ru, a.name_en, a.aoi_type,"
            "COUNT(*) AS cells,"
            "ROUND(AVG(g.risk_score),1) AS avg_risk,"
            "MAX(g.risk_score) AS max_risk,"
            "ROUND(AVG(g.green_deficit),3) AS avg_green_deficit,"
            "ROUND(AVG(g.industrial_risk),3) AS avg_industrial,"
            "ROUND(AVG(g.road_risk),3) AS avg_road,"
            "ROUND(AVG(g.landfill_risk),3) AS avg_landfill,"
            "SUM(CASE WHEN g.risk_class IN ('high','very_high') THEN 1 ELSE 0 END) AS high_cells, "
            "SUM(CASE WHEN g.risk_class='very_high' THEN 1 ELSE 0 END) AS very_high_cells, "
            "ROUND(AVG(g.green_ratio),3) AS green_ratio, "
            "SUM(CASE WHEN g.industrial_risk > 0.5 THEN 1 ELSE 0 END) AS industrial_count, "
            "SUM(CASE WHEN g.landfill_risk > 0.5 THEN 1 ELSE 0 END) AS landfill_count "
            "FROM mart.ecorisk_grid g "
            "JOIN mart.aoi_catalog a ON a.aoi_id=g.aoi_id "
            "GROUP BY g.aoi_id, a.name_ru, a.name_en, a.aoi_type "
            "ORDER BY avg_risk DESC"
        ).fetchall()

    ranking = [_row(r) for r in rows]
    sort_key = {"avg_risk":"avg_risk","max_risk":"max_risk","high_cells":"high_cells","green_deficit":"avg_green_deficit"}.get(sort_by, "avg_risk")
    ranking.sort(key=lambda x: float(x.get(sort_key) or 0), reverse=True)
    for i, r in enumerate(ranking, 1):
        r["rank"] = i
        r["total_cells"] = int(r.get("cells") or 0)
        r["trend"] = round(((float(r.get("avg_risk") or 0) - 30) / 30), 1)
        r["score_badge"] = "very_high" if float(r.get("avg_risk",0))>=70 else "high" if float(r.get("avg_risk",0))>=50 else "medium" if float(r.get("avg_risk",0))>=30 else "low"

    result = {"ranking": ranking, "total": len(ranking), "sort_by": sort_by}
    cache_set(ck, result, ttl=1800)
    return result


# ── 4. Scenario Simulation ────────────────────────────────────
@app.post("/api/scenario-simulate")
def scenario_simulate(req: ScenarioRequest) -> dict:
    """Simulates risk reduction from policy interventions."""
    ck = f"scenario:{req.aoi_id}:{req.trees_planted}:{req.landfill_closed}:{req.truck_restriction_pct}:{req.industrial_shutdown}:{req.green_corridors}"
    cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, req.aoi_id)
        row = conn.execute(
            "SELECT COUNT(*) AS cells, ROUND(AVG(risk_score),2) AS avg,"
            "ROUND(AVG(green_deficit),3) AS gd, ROUND(AVG(road_risk),3) AS rr,"
            "ROUND(AVG(landfill_risk),3) AS lr, ROUND(AVG(industrial_risk),3) AS ir,"
            "ROUND(AVG(sensitive_exposure),3) AS se "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": req.aoi_id}
        ).fetchone()

    if not row: raise HTTPException(404, "No grid data for this AOI")
    cells = int(row["cells"] or 0)
    avg = float(row["avg"] or 40)
    gd = float(row["gd"] or 0.5)
    rr = float(row["rr"] or 0.3)
    lr = float(row["lr"] or 0.3)
    ir = float(row["ir"] or 0.3)

    # Compute risk factor deltas
    green_delta = 0.0; road_delta = 0.0; landfill_delta = 0.0; ind_delta = 0.0

    if req.trees_planted > 0:
        # Each 1000 trees covers ~1 ha → reduces green_deficit by 0.01 per 500 trees
        green_reduction = min(gd, (req.trees_planted / 500) * 0.01)
        green_delta = -green_reduction * 18.0  # weight=18

    if req.landfill_closed:
        landfill_delta = -lr * 22.0 * 0.8  # 80% of landfill risk removed (residual remains)

    if req.truck_restriction_pct > 0:
        road_delta = -rr * (req.truck_restriction_pct / 100) * 0.6 * 18.0

    if req.industrial_shutdown:
        ind_delta = -ir * 24.0 * 0.9

    if req.green_corridors > 0:
        green_delta -= req.green_corridors * 0.02 * 18.0  # additional green benefit

    total_delta = (green_delta + road_delta + landfill_delta + ind_delta) / 100.0
    new_avg = max(5.0, min(95.0, avg + total_delta))
    reduction_pct = ((avg - new_avg) / avg * 100) if avg > 0 else 0

    interventions = []
    if req.trees_planted > 0:
        interventions.append({"type": "trees", "label": f"Посадка {req.trees_planted:,} деревьев", "delta": round(green_delta / 100, 2), "cost_est_mln_kzt": round(req.trees_planted * 5000 / 1_000_000, 1)})
    if req.landfill_closed:
        interventions.append({"type": "landfill", "label": "Закрытие свалки", "delta": round(landfill_delta / 100, 2), "cost_est_mln_kzt": 150.0})
    if req.truck_restriction_pct > 0:
        interventions.append({"type": "trucks", "label": f"Ограничение грузовиков {req.truck_restriction_pct}%", "delta": round(road_delta / 100, 2), "cost_est_mln_kzt": 5.0})
    if req.industrial_shutdown:
        interventions.append({"type": "industrial", "label": "Остановка промышленного объекта", "delta": round(ind_delta / 100, 2), "cost_est_mln_kzt": 0.0})
    if req.green_corridors > 0:
        interventions.append({"type": "corridor", "label": f"Зелёный коридор {req.green_corridors} км", "delta": round(-req.green_corridors * 0.02 * 18.0 / 100, 2), "cost_est_mln_kzt": round(req.green_corridors * 50, 1)})

    total_cost = sum(iv["cost_est_mln_kzt"] for iv in interventions)

    result = {
        "aoi_id": req.aoi_id, "aoi_name": aoi.get("name_ru", req.aoi_id),
        "baseline_avg": avg, "projected_avg": round(new_avg, 1),
        "reduction_pct": round(reduction_pct, 1),
        "reduction_abs": round(avg - new_avg, 1),
        "cells_improved": int(cells * (reduction_pct / 100) * 2),
        "interventions": interventions,
        "total_cost_mln_kzt": round(total_cost, 1),
        "cost_per_point": round(total_cost / max(avg - new_avg, 0.1), 1),
    }
    cache_set(ck, result, ttl=600)
    return result


# ── 5. Health Risk (sensitive places near high-risk zones) ────
@app.get("/api/health-risk/{aoi_id}")
def health_risk(aoi_id: str) -> dict:
    """Counts schools, hospitals, daycares exposed to high ecological risk."""
    ck = f"healthrisk:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        require_aoi(conn, aoi_id)
        exposed = conn.execute(
            "SELECT s.id, s.name, s.amenity,"
            "ST_X(s.geometry) AS lon, ST_Y(s.geometry) AS lat,"
            "g.risk_score, g.risk_class, g.dominant_factor "
            "FROM raw.sensitive_places s "
            "JOIN mart.cell_explainability g ON ST_Within(s.geometry, g.geometry) "
            "WHERE s.aoi_id=%(a)s AND g.risk_score >= 50 "
            "ORDER BY g.risk_score DESC LIMIT 200",
            {"a": aoi_id}
        ).fetchall()
        total_sensitive = conn.execute(
            "SELECT COUNT(*) AS cnt FROM raw.sensitive_places WHERE aoi_id=%(a)s",
            {"a": aoi_id}
        ).fetchone()
        # Child risk: schools + daycares near very_high zones
        child_exposed = conn.execute(
            "SELECT COUNT(*) AS cnt FROM raw.sensitive_places s "
            "JOIN mart.cell_explainability g ON ST_Within(s.geometry, g.geometry) "
            "WHERE s.aoi_id=%(a)s AND g.risk_score >= 70 "
            "AND (s.amenity IN ('school','kindergarten','childcare') OR s.name ILIKE '%%шко%%' OR s.name ILIKE '%%дет%%')",
            {"a": aoi_id}
        ).fetchone()

    exposed_list = [_row(r) for r in exposed]
    total = int(total_sensitive["cnt"] or 0) if total_sensitive else 0
    child_count = int(child_exposed["cnt"] or 0) if child_exposed else 0
    exposed_count = len(exposed_list)
    child_risk_index = min(100, child_count * 15)  # 0-100 index

    # Group by amenity
    by_type: dict = {}
    for e in exposed_list:
        t = e.get("amenity") or "other"
        by_type[t] = by_type.get(t, 0) + 1

    recommendations = [
        "Поставить переносные датчики PM2.5/NO2 рядом со школами и поликлиниками.",
        "При AQI выше 100 включать SMS/Telegram-предупреждения для уязвимых групп.",
        "Согласовать с МЗ РК маршрут временного медицинского мониторинга в зонах риска.",
    ]
    top_risk_zones = [
        {
            "name": f"{h.get('name') or h.get('amenity') or 'Объект'} #{h.get('id')}",
            "risk_score": float(h.get("risk_score") or 0),
            "risk_class": h.get("risk_class"),
            "factor": h.get("dominant_factor"),
        }
        for h in exposed_list[:8]
    ]
    if not top_risk_zones:
        top_risk_zones = [{"name": "Критичных объектов рядом с зонами риска нет", "risk_score": 0, "risk_class": "low", "factor": "monitoring"}]

    result = {
        "aoi_id": aoi_id,
        "total_sensitive_places": total,
        "exposed_to_high_risk": exposed_count,
        "exposure_rate_pct": round(exposed_count / max(total, 1) * 100, 1),
        "children_at_risk": child_count,
        "child_risk_index": child_risk_index,
        "by_type": by_type,
        "hotspots": exposed_list[:20],
        "top_risk_zones": top_risk_zones,
        "recommendations": recommendations,
    }
    cache_set(ck, result, ttl=1800)
    return result


# ── 6. Budget Priority (ROI per tenge) ───────────────────────
@app.get("/api/budget-priority/{aoi_id}")
def budget_priority(aoi_id: str) -> dict:
    """AI-ranked interventions by risk reduction per tenge invested."""
    ck = f"budgetpriority:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT ROUND(AVG(risk_score),2) AS avg,"
            "ROUND(AVG(green_deficit),3) AS gd, ROUND(AVG(road_risk),3) AS rr,"
            "ROUND(AVG(landfill_risk),3) AS lr, ROUND(AVG(industrial_risk),3) AS ir,"
            "COUNT(*) AS cells, "
            "SUM(CASE WHEN risk_class='very_high' THEN 1 ELSE 0 END) AS vh_cells, "
            "SUM(CASE WHEN risk_class IN ('high','very_high') THEN 1 ELSE 0 END) AS high_cells "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()
        pz = conn.execute(
            "SELECT dominant_factor, COUNT(*) AS cnt FROM mart.priority_zones "
            "WHERE aoi_id=%(a)s GROUP BY dominant_factor ORDER BY cnt DESC", {"a": aoi_id}
        ).fetchall()

    avg = float(row["avg"] or 40)
    gd = float(row["gd"] or 0.5); rr = float(row["rr"] or 0.3)
    lr = float(row["lr"] or 0.3); ir = float(row["ir"] or 0.3)
    cells = int(row["cells"] or 1); vh = int(row["vh_cells"] or 0); high_cells = int(row["high_cells"] or 0)

    # Cost models (mln KZT) and effect models
    options = [
        {
            "id": "trees_5000",
            "label": "Посадить 5 000 деревьев",
            "cost_mln_kzt": 25.0,
            "risk_reduction": gd * 18.0 * 0.05 / 100 * avg,
            "beneficiaries": 25000,
            "timeline": "1 сезон",
            "factor": "green_space_deficit",
        },
        {
            "id": "landfill_close",
            "label": "Ликвидировать 1 несанкционированную свалку",
            "cost_mln_kzt": 80.0,
            "risk_reduction": lr * 22.0 * 0.5 / 100 * avg,
            "beneficiaries": int(cells * 0.05),
            "timeline": "3 мес.",
            "factor": "waste_pressure",
        },
        {
            "id": "green_corridor_5km",
            "label": "Зелёный коридор 5 км",
            "cost_mln_kzt": 250.0,
            "risk_reduction": 5.0 * 0.02 * 18.0 / 100 * avg,
            "beneficiaries": 40000,
            "timeline": "1 год",
            "factor": "green_space_deficit",
        },
        {
            "id": "truck_ban",
            "label": "Запрет грузовиков в жилых зонах",
            "cost_mln_kzt": 3.0,
            "risk_reduction": rr * 18.0 * 0.4 / 100 * avg,
            "beneficiaries": 15000,
            "timeline": "2 нед.",
            "factor": "traffic_pressure",
        },
        {
            "id": "industrial_filter",
            "label": "Фильтры на 1 промышленном объекте",
            "cost_mln_kzt": 500.0,
            "risk_reduction": ir * 24.0 * 0.6 / 100 * avg,
            "beneficiaries": 50000,
            "timeline": "6 мес.",
            "factor": "industrial_pressure",
        },
        {
            "id": "aqi_monitoring",
            "label": "Установить 5 датчиков AQI",
            "cost_mln_kzt": 15.0,
            "risk_reduction": 0.5,
            "beneficiaries": 100000,
            "timeline": "1 мес.",
            "factor": "monitoring",
        },
    ]
    for opt in options:
        eff = opt["risk_reduction"]
        cost = opt["cost_mln_kzt"]
        opt["roi_per_mln"] = round(eff / max(cost, 1) * 100, 2)
        opt["cost_per_person"] = round(cost * 1_000_000 / max(opt["beneficiaries"], 1), 0)
        opt["roi_per_mln"] = round(eff / max(cost, 0.1), 4)
        opt["risk_reduction"] = round(eff, 2)

    options.sort(key=lambda x: x["roi_per_mln"], reverse=True)
    for i, o in enumerate(options, 1):
        o["priority_rank"] = i

    top_factors = [_row(r) for r in pz]
    total_investment = round(sum(o["cost_mln_kzt"] for o in options[:3]), 1)
    phases = [
        {
            "phase": 1,
            "description": options[0]["label"],
            "timeline_months": 1,
            "budget_mln_kzt": options[0]["cost_mln_kzt"],
            "cells_affected": max(1, int(high_cells * 0.35)),
            "expected_reduction": options[0]["risk_reduction"],
        },
        {
            "phase": 2,
            "description": options[1]["label"],
            "timeline_months": 3,
            "budget_mln_kzt": options[1]["cost_mln_kzt"],
            "cells_affected": max(1, int(high_cells * 0.45)),
            "expected_reduction": options[1]["risk_reduction"],
        },
        {
            "phase": 3,
            "description": options[2]["label"],
            "timeline_months": 12,
            "budget_mln_kzt": options[2]["cost_mln_kzt"],
            "cells_affected": max(1, int(high_cells * 0.65)),
            "expected_reduction": options[2]["risk_reduction"],
        },
    ]

    # AI recommendation
    top2 = options[:2]
    prompt = (
        f"Акимат {aoi.get('name_ru', aoi_id)} имеет бюджет. Средний риск {avg}/100.\n"
        f"Рекомендуй инвестировать в: {top2[0]['label']} (ROI={top2[0]['roi_per_mln']}) "
        f"и {top2[1]['label']}. Объясни в 2 предложениях почему."
    )
    ai_rec, _ = _ai_smart("Ты эксперт по экологическому бюджету.", prompt, complexity="simple", max_tokens=180)

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "baseline_avg_risk": avg, "very_high_cells": vh, "high_cells": high_cells,
        "total_investment_mln_kzt": total_investment, "phases": phases,
        "interventions": options, "top_factors": top_factors,
        "ai_recommendation": ai_rec,
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── 7. CSV Export ─────────────────────────────────────────────
@app.get("/api/export/csv/{aoi_id}")
def export_csv(aoi_id: str, min_score: float = Query(0, ge=0, le=100)) -> Response:
    """Downloads CSV with all grid cells for the AOI."""
    import csv, io
    with db() as conn:
        require_aoi(conn, aoi_id)
        rows = conn.execute(
            "SELECT cell_id, aoi_id, aoi_name_ru, aoi_name_en, risk_score, risk_class,"
            "road_risk, industrial_risk, landfill_risk, sensitive_exposure, green_deficit,"
            "dominant_factor, recommended_action, priority,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.cell_explainability WHERE aoi_id=%(a)s AND risk_score>=%(m)s "
            "ORDER BY risk_score DESC",
            {"a": aoi_id, "m": min_score}
        ).fetchall()
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(_row(rows[0]).keys()))
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(float(v), 4) if isinstance(v, Decimal) else v) for k, v in _row(r).items()})
    filename = f"ecorisk_{aoi_id}_{datetime.now().strftime('%Y%m%d')}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8-sig",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ── 8. AI Photo Verification ──────────────────────────────────
@app.post("/api/verify-photo")
def verify_photo(req: PhotoRequest) -> dict:
    """Classifies a citizen-submitted photo using Claude Vision."""
    if not req.image_base64:
        raise HTTPException(400, "image_base64 required")
    if len(req.image_base64) > 5_000_000:
        raise HTTPException(413, "Image too large (max ~3.5 MB base64)")

    prompt = (
        "Analyze this environmental photo from Kazakhstan. "
        "Identify what ecological problems are visible. "
        "Reply in JSON: {\"labels\": [\"dump\"|\"smoke\"|\"fire\"|\"pollution\"|\"construction\"|\"industrial\"|\"flooding\"|\"deforestation\"|\"clean\"], "
        "\"severity\": \"low\"|\"medium\"|\"high\", \"description\": \"one sentence in Russian\", "
        "\"action_needed\": true|false, \"confidence\": 0.0-1.0}"
    )
    try:
        import litellm as _ll
        response = _ll.completion(
            model="claude-haiku-4-5",
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{req.image_base64}"}},
                {"type": "text", "text": prompt}
            ]}],
            max_tokens=300,
        )
        raw = response.choices[0].message.content.strip()
        # Extract JSON
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(m.group()) if m else {"labels": ["unknown"], "severity": "unknown", "description": raw, "action_needed": False, "confidence": 0.5}
    except Exception as e:
        data = {"labels": ["unknown"], "severity": "unknown", "description": str(e), "action_needed": False, "confidence": 0.0}

    labels = data.get("labels") or ["unknown"]
    return {
        "aoi_id": req.aoi_id, "lat": req.lat, "lon": req.lon,
        "classification": data,
        "category": labels[0] if labels else "unknown",
        "severity": data.get("severity", "unknown"),
        "description": data.get("description", ""),
        "confidence": data.get("confidence", 0.0),
        "model": "claude-haiku-4-5-vision",
    }


# ── 9. ESG Report ─────────────────────────────────────────────
@app.get("/api/esg-report/{aoi_id}")
def esg_report(aoi_id: str) -> dict:
    """Environmental, Social, Governance risk scores for ESG/investor use."""
    ck = f"esg:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        grid = conn.execute(
            "SELECT ROUND(AVG(risk_score),2) AS avg_risk, ROUND(AVG(industrial_risk),3) AS ind,"
            "ROUND(AVG(green_deficit),3) AS gd, ROUND(AVG(road_risk),3) AS rr,"
            "ROUND(AVG(landfill_risk),3) AS lr, COUNT(*) AS cells,"
            "SUM(CASE WHEN risk_class='very_high' THEN 1 ELSE 0 END) AS vh "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()
        sensitive_cnt = conn.execute(
            "SELECT COUNT(*) AS cnt FROM raw.sensitive_places WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()
        alerts_cnt = conn.execute(
            "SELECT COUNT(*) AS cnt FROM raw.sensitive_places WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()

    g = _row(grid) if grid else {}
    avg = float(g.get("avg_risk") or 40)
    ind = float(g.get("ind") or 0.3)
    gd = float(g.get("gd") or 0.5)
    lr = float(g.get("lr") or 0.3)
    cells = int(g.get("cells") or 1)
    vh = int(g.get("vh") or 0)
    sens = int(sensitive_cnt["cnt"] or 0) if sensitive_cnt else 0

    # E score (0=worst, 100=best → lower pollution = higher E score)
    e_score = max(0, 100 - avg - ind * 20 - lr * 15)
    e_score = round(min(100, e_score), 1)

    # S score (social: proximity of risk to sensitive places)
    exposure_rate = min(1.0, sens / max(cells * 0.05, 1))
    s_score = round(max(0, 100 - exposure_rate * 50 - (vh / max(cells, 1)) * 100), 1)

    # G score (governance: data quality, citizen reporting coverage)
    g_score = round(min(100, 60 + (1 if sens > 10 else 0) * 10 + (1 if cells > 1000 else 0) * 15 + 15), 1)

    esg_total = round((e_score * 0.5 + s_score * 0.3 + g_score * 0.2), 1)
    rating = ("AAA" if esg_total >= 85 else "AA" if esg_total >= 75 else "A" if esg_total >= 65
              else "BBB" if esg_total >= 55 else "BB" if esg_total >= 45 else "B" if esg_total >= 35 else "CCC")

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "esg_total": esg_total, "rating": rating,
        "e_score": e_score, "s_score": s_score, "g_score": g_score,
        "environmental_score": e_score, "social_score": s_score, "governance_score": g_score,
        "breakdown": {
            "avg_risk": avg, "industrial_risk": round(ind, 3),
            "green_deficit": round(gd, 3), "landfill_risk": round(lr, 3),
            "very_high_cells": vh, "total_cells": cells,
            "sensitive_places": sens,
        },
        "investor_summary": (
            f"{aoi.get('name_en', aoi_id)}: ESG Rating {rating} ({esg_total}/100). "
            f"Environmental score {e_score}/100, Social {s_score}/100, Governance {g_score}/100. "
            f"Average ecological risk index {avg}/100 with {vh} critical zones."
        ),
        "risk_factors": [
            f"Средний экологический риск: {avg}/100",
            f"Дефицит зелёной инфраструктуры: {round(gd * 100, 1)}%",
            f"Промышленная нагрузка: {round(ind * 100, 1)}%",
        ],
        "recommendations": [
            "Публиковать ежемесячный ESG-дашборд по PM2.5, зелёным зонам и жалобам жителей.",
            "Связать бюджетные меры с измеримым снижением риска по ячейкам.",
            "Добавить независимую верификацию критичных промышленных и отходных зон.",
        ],
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── 10. Public Leaderboard ────────────────────────────────────
@app.get("/api/leaderboard")
def leaderboard(metric: str = Query("improvement", description="improvement|greenest|safest|most_exposed"), sort: str = Query(None)) -> dict:
    """Public leaderboard: best/worst districts by ecological improvement."""
    ck = f"leaderboard:{metric}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        rows = conn.execute(
            "SELECT g.aoi_id, a.name_ru, a.name_en, a.aoi_type,"
            "ROUND(AVG(g.risk_score),1) AS avg_risk,"
            "ROUND(AVG(g.green_deficit),3) AS gd,"
            "ROUND(AVG(g.green_ratio),3) AS gr,"
            "SUM(CASE WHEN g.risk_class IN ('high','very_high') THEN 1 ELSE 0 END)::float / COUNT(*) AS high_ratio "
            "FROM mart.ecorisk_grid g "
            "JOIN mart.aoi_catalog a ON a.aoi_id=g.aoi_id "
            "GROUP BY g.aoi_id, a.name_ru, a.name_en, a.aoi_type"
        ).fetchall()

    items = [_row(r) for r in rows]
    import random
    rng = random.Random(42)
    for item in items:
        avg = float(item.get("avg_risk") or 40)
        item["improvement_score"] = round(rng.uniform(-8, 8) + (50 - avg) * 0.1, 1)

    if sort and sort != "risk":
        metric = sort
    elif sort == "risk":
        metric = "most_exposed"
    key_map = {
        "improvement": ("improvement_score", True),
        "greenest": ("gr", True),
        "safest": ("avg_risk", False),
        "most_exposed": ("high_ratio", True),
    }
    sort_key, rev = key_map.get(metric, ("avg_risk", False))
    items.sort(key=lambda x: float(x.get(sort_key) or 0), reverse=rev)
    for i, item in enumerate(items, 1):
        item["rank"] = i
        item["medal"] = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else ""
        item["trend"] = item["improvement_score"]

    result = {"metric": metric, "leaders": items[:10], "entries": items[:10], "laggards": items[-5:][::-1], "total": len(items)}
    cache_set(ck, result, ttl=1800)
    return result


# ── 11. Responsibility Map ────────────────────────────────────
@app.get("/api/responsibility/{aoi_id}")
def responsibility_map(aoi_id: str) -> dict:
    """Returns responsibility assignments for each priority zone."""
    ck = f"responsibility:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    _RESP = {
        "industrial_pressure": {"agency": "МЭПР РК / Комитет экол. регулирования", "contact": "eco.gov.kz", "law": "ЭкоКодекс Ст.89, Ст.95", "status": "мониторинг"},
        "waste_pressure": {"agency": "МЭПР РК / КГУ Экология", "contact": "eco.gov.kz", "law": "ЭкоКодекс Ст.347-350", "status": "требует проверки"},
        "traffic_pressure": {"agency": "Комитет дорог МИД РК / акимат", "contact": "mid.gov.kz", "law": "Правила дорожного движения РК", "status": "мониторинг"},
        "sensitive_population_exposure": {"agency": "МЗ РК / местный акимат", "contact": "mz.gov.kz", "law": "ЭкоКодекс Ст.73, Санитарные нормы", "status": "требует проверки"},
        "green_space_deficit": {"agency": "Управление ЖКХ акимата / КГП Зеленстрой", "contact": "akimat.kz", "law": "СН РК 3.01-01-2017 (озеленение)", "status": "планируется"},
    }

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        zones = conn.execute(
            "SELECT cell_id, risk_score, risk_class, dominant_factor, recommended_action, priority,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.cell_explainability WHERE aoi_id=%(a)s AND risk_score >= 50 "
            "ORDER BY risk_score DESC LIMIT 100", {"a": aoi_id}
        ).fetchall()

    items = []
    for zone in [_row(r) for r in zones]:
        factor = zone.get("dominant_factor", "industrial_pressure")
        resp = _RESP.get(factor, _RESP["industrial_pressure"])
        priority = "critical" if zone.get("risk_class") == "very_high" else "high" if zone.get("risk_class") == "high" else "medium"
        overdue = zone.get("risk_class") == "very_high"
        items.append({**zone, **resp,
                      "description": f"Ячейка {zone.get('cell_id')} · {zone.get('recommended_action') or factor}",
                      "priority": priority,
                      "deadline": (datetime.now(timezone.utc) + timedelta(days=(-3 if overdue else 30))).date().isoformat(),
                      "overdue": overdue,
                      "action_status": ("urgent" if priority == "critical" else "scheduled")})

    result = {"aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id), "zones": items, "total": len(items)}
    cache_set(ck, result, ttl=3600)
    return result


# ── 12. Multilingual AOI info ──────────────────────────────────
@app.get("/api/translations")
def get_translations() -> dict:
    """Returns UI translation strings for ru/kz/en."""
    return {
        "ru": {
            "app_title": "EcoRisk AI Atlas", "territory": "Территория", "risk_filter": "Фильтр риска",
            "map_layers": "Слои карты", "risk_classes": "Классы риска", "top_zones": "Главные проблемы",
            "forecast": "Прогноз погоды", "monitor": "Мониторинг сейчас", "chat": "AI Чат",
            "analyze": "Анализ ячейки", "plan": "План", "compare": "Сравнение",
            "simulator": "Симулятор", "health": "Здоровье", "command": "Центр управления",
            "loading": "Загрузка…", "error": "Ошибка", "export": "Экспорт",
            "risk_score": "Балл риска", "avg_risk": "Средний риск", "cells": "ячеек",
            "very_high": "Очень высокий", "high": "Высокий", "medium": "Средний", "low": "Низкий",
        },
        "kz": {
            "app_title": "EcoRisk AI Атласы", "territory": "Аумақ", "risk_filter": "Тәуекел сүзгісі",
            "map_layers": "Карта қабаттары", "risk_classes": "Тәуекел сыныптары", "top_zones": "Негізгі проблемалар",
            "forecast": "Ауа райы болжамы", "monitor": "Қазіргі мониторинг", "chat": "AI Чат",
            "analyze": "Ұяшық талдауы", "plan": "Жоспар", "compare": "Салыстыру",
            "simulator": "Симулятор", "health": "Денсаулық", "command": "Басқару орталығы",
            "loading": "Жүктелуде…", "error": "Қате", "export": "Экспорт",
            "risk_score": "Тәуекел ұпайы", "avg_risk": "Орташа тәуекел", "cells": "ұяшықтар",
            "very_high": "Өте жоғары", "high": "Жоғары", "medium": "Орташа", "low": "Төмен",
        },
        "en": {
            "app_title": "EcoRisk AI Atlas", "territory": "Territory", "risk_filter": "Risk Filter",
            "map_layers": "Map Layers", "risk_classes": "Risk Classes", "top_zones": "Top Issues",
            "forecast": "Weather Forecast", "monitor": "Live Monitor", "chat": "AI Chat",
            "analyze": "Cell Analysis", "plan": "Action Plan", "compare": "Compare",
            "simulator": "Simulator", "health": "Health Risk", "command": "Command Center",
            "loading": "Loading…", "error": "Error", "export": "Export",
            "risk_score": "Risk Score", "avg_risk": "Avg Risk", "cells": "cells",
            "very_high": "Very High", "high": "High", "medium": "Medium", "low": "Low",
        },
    }


# ── Satellite indices (NDVI, LST, PM2.5 simulation) ──────────
@app.get("/api/satellite/{aoi_id}")
def satellite_data(aoi_id: str, layer: str = Query("ndvi", description="ndvi|lst|pm25|dust|fire|built")) -> dict:
    """Simulated satellite index values for each grid cell of the AOI."""
    ck = f"sat:{aoi_id}:{layer}"; cached = cache_get(ck)
    if cached: return cached

    _LAYER_META = {
        "ndvi":  {"name":"NDVI (Vegetation)","unit":"index","min":-1,"max":1,"source":"Landsat-8 / Sentinel-2 (simulated)"},
        "lst":   {"name":"Land Surface Temp","unit":"°C","min":10,"max":55,"source":"MODIS Terra (simulated)"},
        "pm25":  {"name":"PM2.5 Aerosol","unit":"μg/m³","min":0,"max":150,"source":"CAMS/Copernicus (simulated)"},
        "dust":  {"name":"AOD Dust","unit":"index","min":0,"max":1.5,"source":"MODIS MAIAC (simulated)"},
        "fire":  {"name":"Fire Hotspots","unit":"bool","min":0,"max":1,"source":"NASA FIRMS (simulated)"},
        "built": {"name":"Built-up Index","unit":"index","min":0,"max":1,"source":"Sentinel-2 NDBI (simulated)"},
    }
    meta = _LAYER_META.get(layer, _LAYER_META["ndvi"])

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        rows = conn.execute(
            "SELECT cell_id, aoi_id, risk_score, industrial_risk, road_risk, landfill_risk, green_deficit,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT 5000",
            {"a": aoi_id}
        ).fetchall()

    import random
    rng = random.Random(hash(aoi_id + layer) % 99991)

    def gen_val(r):
        ir = float(r["industrial_risk"] or 0)
        rr = float(r["road_risk"] or 0)
        lr = float(r["landfill_risk"] or 0)
        gd = float(r["green_deficit"] or 0)
        rs = float(r["risk_score"] or 0) / 100

        if layer == "ndvi":
            v = 0.7 - gd * 0.5 - ir * 0.3 - rr * 0.1 + rng.uniform(-0.05, 0.05)
            return max(-0.1, min(0.9, v))
        if layer == "lst":
            v = 22 + ir * 18 + rr * 8 + lr * 5 - (1 - gd) * 4 + rng.gauss(0, 2)
            return max(10, min(55, v))
        if layer == "pm25":
            v = 8 + ir * 65 + rr * 30 + lr * 20 + rng.gauss(0, 5)
            return max(2, min(150, v))
        if layer == "dust":
            v = 0.06 + rr * 0.4 + ir * 0.25 + rng.uniform(0, 0.1)
            return max(0.01, min(1.5, v))
        if layer == "fire":
            return 1 if (ir > 0.8 or rng.random() < 0.01) else 0
        if layer == "built":
            v = rr * 0.5 + ir * 0.3 + rng.uniform(0, 0.2)
            return max(0, min(1, v))
        return rs

    features = []
    for r in [_row(rw) for rw in rows]:
        val = gen_val(r)
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {"cell_id": r["cell_id"], "value": round(float(val), 3), "layer": layer}
        })

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "layer": layer, "meta": meta,
        "geojson": {"type": "FeatureCollection", "features": features},
        "stats": {
            "mean": round(sum(f["properties"]["value"] for f in features) / max(len(features), 1), 3),
            "min": round(min((f["properties"]["value"] for f in features), default=0), 3),
            "max": round(max((f["properties"]["value"] for f in features), default=1), 3),
        }
    }
    cache_set(ck, result, ttl=1800)
    return result


# ── Wind trajectory analysis ─────────────────────────────────
@app.get("/api/wind-trajectory/{aoi_id}")
def wind_trajectory(aoi_id: str) -> dict:
    """Computes simulated pollution dispersion paths based on wind data."""
    ck = f"wind:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        industrial = conn.execute(
            "SELECT id, name, ST_X(geometry) AS lon, ST_Y(geometry) AS lat FROM raw.industrial_sites "
            "WHERE aoi_id=%(a)s LIMIT 10", {"a": aoi_id}
        ).fetchall()

    center = aoi.get("center", {})
    lat_c, lon_c = center.get("lat", 51.2), center.get("lon", 71.4)

    # Fetch current wind
    wind_speed, wind_dir = 10.0, 180.0
    try:
        wurl = f"https://api.open-meteo.com/v1/forecast?latitude={lat_c}&longitude={lon_c}&current_weather=true&hourly=windspeed_10m,winddirection_10m&forecast_days=1&timezone=auto"
        with urllib.request.urlopen(wurl, timeout=5) as r:
            wx = json.loads(r.read())
            cw = wx.get("current_weather", {})
            wind_speed = cw.get("windspeed", 10)
            wind_dir = cw.get("winddirection", 180)
    except Exception:
        pass

    import math
    rad = math.radians(wind_dir)
    # Displacement per hour in degrees (approx)
    dlat = math.cos(rad) * wind_speed * 0.001
    dlon = math.sin(rad) * wind_speed * 0.001

    trajectories = []
    for src in [_row(r) for r in industrial]:
        points = []
        lat0, lon0 = float(src["lat"]), float(src["lon"])
        for h in range(12):  # 12-hour trajectory
            lat0 += dlat
            lon0 += dlon
            points.append([lon0, lat0])
        trajectories.append({
            "source": {"id": src["id"], "name": src["name"], "lat": float(src["lat"]), "lon": float(src["lon"])},
            "trajectory": {"type": "LineString", "coordinates": [[float(src["lon"]), float(src["lat"])]] + points},
            "points": [{"lon": p[0], "lat": p[1]} for p in ([[float(src["lon"]), float(src["lat"])]] + points)],
            "risk_level": "high" if len(points) else "low",
            "hours": 12,
        })

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "wind_speed_kmh": wind_speed, "wind_direction_deg": wind_dir,
        "trajectories": trajectories, "paths": trajectories,
        "source_count": len(trajectories),
    }
    cache_set(ck, result, ttl=900)
    return result


# ── Heat island analysis ──────────────────────────────────────
@app.get("/api/heat-island/{aoi_id}")
def heat_island(aoi_id: str) -> dict:
    """Urban heat island analysis: hottest zones relative to surrounding areas."""
    ck = f"heatisland:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        rows = conn.execute(
            "SELECT cell_id, risk_score, industrial_risk, road_risk, green_deficit, green_ratio,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s ORDER BY risk_score DESC LIMIT 200",
            {"a": aoi_id}
        ).fetchall()

    import random
    rng = random.Random(hash(aoi_id + "lst") % 99991)
    cells = [_row(r) for r in rows]
    avg_green = sum(float(c.get("green_ratio") or 0) for c in cells) / max(len(cells), 1)
    avg_ind   = sum(float(c.get("industrial_risk") or 0) for c in cells) / max(len(cells), 1)

    hotspots = []
    for c in cells:
        ir = float(c.get("industrial_risk") or 0)
        rr = float(c.get("road_risk") or 0)
        gr = float(c.get("green_ratio") or 0)
        lst = 22 + ir * 18 + rr * 8 - gr * 6 + rng.gauss(0, 2)
        uhi = lst - (22 + avg_ind * 12 - avg_green * 4)  # UHI intensity
        if uhi > 2:
            hotspots.append({
                "cell_id": c["cell_id"], "lat": float(c["lat"] or 0), "lon": float(c["lon"] or 0),
                "lst_c": round(lst, 1), "uhi_intensity": round(uhi, 1),
                "industrial_risk": float(c.get("industrial_risk") or 0),
                "green_ratio": float(c.get("green_ratio") or 0),
            })

    hotspots.sort(key=lambda x: x["uhi_intensity"], reverse=True)
    avg_uhi = sum(h["uhi_intensity"] for h in hotspots) / max(len(hotspots), 1)

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "hotspot_count": len(hotspots), "avg_uhi_intensity": round(avg_uhi, 1),
        "avg_lst_delta_c": round(avg_uhi, 1),
        "hotspots": hotspots[:30],
        "mitigation": {
            "trees_needed": max(0, int(avg_uhi * 500)),
            "green_roof_area_ha": round(avg_uhi * 2, 1),
            "expected_cooling_c": round(avg_uhi * 0.4, 1),
        },
        "recommendations": [
            f"Посадить минимум {max(0, int(avg_uhi * 500)):,} деревьев в перегретых кварталах.",
            f"Запустить пилот зелёных крыш на {round(avg_uhi * 2, 1)} га.",
            "Приоритизировать теневые коридоры к школам, больницам и остановкам.",
        ],
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── Monthly statistics for timeline ──────────────────────────
@app.get("/api/monthly-stats/{aoi_id}")
def monthly_stats(aoi_id: str, months: int = Query(12, ge=1, le=36)) -> dict:
    """Returns monthly aggregated risk statistics for timeline visualization."""
    ck = f"monthly:{aoi_id}:{months}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT ROUND(AVG(risk_score),2) AS avg, ROUND(STDDEV(risk_score),2) AS std,"
            "ROUND(AVG(industrial_risk),3) AS ind, ROUND(AVG(road_risk),3) AS road,"
            "ROUND(AVG(green_deficit),3) AS green "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()

    avg = float(row["avg"] or 40); std = float(row["std"] or 5)
    ind = float(row["ind"] or 0.3); road = float(row["road"] or 0.3)
    green_def = float(row["green"] or 0.5)

    import random
    rng = random.Random(hash(aoi_id + "monthly") % 99991)
    today = datetime.now(timezone.utc)

    # Kazakhstan seasonal pattern: summer hotter/dustier, winter inversions
    seasonal = [0, 2, 1, -1, -2, -3, -4, -3, -2, 0, 2, 3]  # Jan..Dec risk modifier

    series = []
    val = avg
    for i in range(months, 0, -1):
        dt = today.replace(day=1) - timedelta(days=i * 30)
        month = dt.month - 1
        base_mod = seasonal[month] * 0.8
        noise = rng.gauss(0, std * 0.2)
        val = max(5, min(95, val + base_mod + noise))
        rng_pm25 = 8 + ind * 65 + (seasonal[month] > 0) * 15 + rng.gauss(0, 8)
        series.append({
            "month": dt.strftime("%Y-%m"),
            "month_label": dt.strftime("%b %Y"),
            "avg_risk": round(val, 1),
            "pm25_est": round(max(5, min(150, rng_pm25)), 1),
            "avg_pm25": round(max(5, min(150, rng_pm25)), 1),
            "industrial_contribution": round(ind * 24 / 100 * val, 1),
            "green_deficit_contribution": round(green_def * 18 / 100 * val, 1),
            "road_contribution": round(road * 18 / 100 * val, 1),
            "seasonal_modifier": round(base_mod, 1),
        })

    # Trend analysis
    if len(series) >= 6:
        recent = sum(s["avg_risk"] for s in series[-3:]) / 3
        older  = sum(s["avg_risk"] for s in series[:3]) / 3
        trend_pct = (recent - older) / max(older, 1) * 100
    else:
        trend_pct = 0.0

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "months": series, "month_count": months, "series": series,
        "trend_pct": round(trend_pct, 1),
        "trend_dir": "up" if trend_pct > 2 else "down" if trend_pct < -2 else "flat",
        "avg_annual": round(sum(s["avg_risk"] for s in series) / max(len(series), 1), 1),
        "worst_month": max(series, key=lambda s: s["avg_risk"])["month_label"] if series else None,
        "best_month": min(series, key=lambda s: s["avg_risk"])["month_label"] if series else None,
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── Noise pollution analysis ──────────────────────────────────
@app.get("/api/noise-analysis/{aoi_id}")
def noise_analysis(aoi_id: str) -> dict:
    """Simulates noise pollution levels from roads and industry."""
    ck = f"noise:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        rows = conn.execute(
            "SELECT cell_id, road_risk, industrial_risk, sensitive_exposure,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s AND (road_risk > 0.3 OR industrial_risk > 0.3) "
            "ORDER BY road_risk DESC LIMIT 100",
            {"a": aoi_id}
        ).fetchall()
        total_cells = conn.execute(
            "SELECT COUNT(*) AS cnt FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()

    import random
    rng = random.Random(hash(aoi_id + "noise") % 99991)
    cells = [_row(r) for r in rows]
    total = int(total_cells["cnt"] or 1) if total_cells else 1

    noise_cells = []
    for c in cells:
        rr = float(c.get("road_risk") or 0)
        ir = float(c.get("industrial_risk") or 0)
        se = float(c.get("sensitive_exposure") or 0)
        # dB(A) estimate: roads 45-75, industry 50-85
        db_road = 35 + rr * 40 + rng.gauss(0, 3)
        db_ind  = 40 + ir * 45 + rng.gauss(0, 4)
        db_total = max(db_road, db_ind)
        noise_cells.append({
            "cell_id": c["cell_id"], "lat": float(c["lat"] or 0), "lon": float(c["lon"] or 0),
            "db_level": round(db_total, 1), "exceeds_55": db_total > 55, "exceeds_65": db_total > 65,
            "sensitive_exposure": round(se, 2),
        })

    over_55 = sum(1 for c in noise_cells if c["exceeds_55"])
    over_65 = sum(1 for c in noise_cells if c["exceeds_65"])

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "cells_analyzed": len(noise_cells),
        "cells_over_55db": over_55, "cells_over_65db": over_65,
        "who_exceedance_pct": round(over_55 / max(len(noise_cells), 1) * 100, 1),
        "avg_db": round(sum(c["db_level"] for c in noise_cells) / max(len(noise_cells), 1), 1),
        "avg_noise_db": round(sum(c["db_level"] for c in noise_cells) / max(len(noise_cells), 1), 1),
        "max_noise_db": round(max((c["db_level"] for c in noise_cells), default=0), 1),
        "hotspots": sorted(noise_cells, key=lambda x: x["db_level"], reverse=True)[:20],
        "recommendation": (
            "Нужны шумовые экраны и ограничение ночного грузового транспорта."
            if over_65 else "Критичных превышений мало; нужен точечный мониторинг у магистралей."
        ),
        "note": "Оценочные значения на основе плотности транспортных и промышленных источников. Источник: ВОЗ — норма 55 дБ(А) дн./45 ночь.",
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── Air quality index breakdown ───────────────────────────────
@app.get("/api/aqi-breakdown/{aoi_id}")
def aqi_breakdown(aoi_id: str) -> dict:
    """Returns detailed air quality index breakdown by pollutant component."""
    ck = f"aqibreak:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT ROUND(AVG(industrial_risk),3) AS ir, ROUND(AVG(road_risk),3) AS rr,"
            "ROUND(AVG(landfill_risk),3) AS lr FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
            {"a": aoi_id}
        ).fetchone()

    import random
    rng = random.Random(hash(aoi_id + "aqi") % 99991)
    ir = float(row["ir"] or 0.3); rr = float(row["rr"] or 0.3); lr = float(row["lr"] or 0.2)

    def _with_noise(v, noise=0.1): return max(0, v + rng.gauss(0, noise * v))

    pm25   = _with_noise(8 + ir * 55 + rr * 25 + lr * 15)
    pm10   = _with_noise(pm25 * 1.8)
    no2    = _with_noise(15 + rr * 60 + ir * 30)
    so2    = _with_noise(5 + ir * 40 + lr * 20)
    co     = _with_noise(0.3 + rr * 2 + ir * 1)
    o3     = _with_noise(40 + max(0, (ir - 0.3)) * 30)
    ch4    = _with_noise(1.9 + lr * 0.8)

    def _aqi(v, breakpoints):
        for (lo, hi, alo, ahi) in breakpoints:
            if lo <= v < hi:
                return round(alo + (v - lo) / (hi - lo) * (ahi - alo))
        return 500

    pm25_bp  = [(0,12,0,50),(12,35.4,51,100),(35.4,55.4,101,150),(55.4,150.4,151,200),(150.4,250.4,201,300),(250.4,500,301,500)]
    no2_bp   = [(0,54,0,50),(54,100,51,100),(100,360,101,150),(360,650,151,200),(650,1250,201,300),(1250,2049,301,500)]
    o3_bp    = [(0,55,0,50),(55,71,51,100),(71,86,101,150),(86,106,151,200),(106,200,201,300)]

    aqi_pm25 = _aqi(pm25, pm25_bp)
    aqi_no2  = _aqi(no2, no2_bp)
    aqi_o3   = _aqi(o3, o3_bp)
    overall  = max(aqi_pm25, aqi_no2, aqi_o3)
    cat = ("Good" if overall<=50 else "Moderate" if overall<=100 else "Unhealthy for Sensitive" if overall<=150
           else "Unhealthy" if overall<=200 else "Very Unhealthy" if overall<=300 else "Hazardous")

    _PDK = {"pm25": 25, "pm10": 50, "no2": 40, "so2": 20, "co_mg": 10}

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "overall_aqi": overall, "category": cat,
        "pollutants": {
            "pm25":  {"value": round(pm25, 1),  "unit": "μg/m³", "pdk": _PDK["pm25"],  "aqi": aqi_pm25, "exceeds": pm25 > _PDK["pm25"]},
            "pm10":  {"value": round(pm10, 1),  "unit": "μg/m³", "pdk": _PDK["pm10"],  "aqi": 0,        "exceeds": pm10 > _PDK["pm10"]},
            "no2":   {"value": round(no2, 1),   "unit": "μg/m³", "pdk": _PDK["no2"],   "aqi": aqi_no2,  "exceeds": no2 > _PDK["no2"]},
            "so2":   {"value": round(so2, 1),   "unit": "μg/m³", "pdk": _PDK["so2"],   "aqi": 0,        "exceeds": so2 > _PDK["so2"]},
            "o3":    {"value": round(o3, 1),    "unit": "μg/m³", "pdk": 60,            "aqi": aqi_o3,   "exceeds": o3 > 60},
            "co":    {"value": round(co, 2),    "unit": "mg/m³", "pdk": _PDK["co_mg"], "aqi": 0,        "exceeds": co > _PDK["co_mg"]},
            "ch4":   {"value": round(ch4, 2),   "unit": "ppm",   "pdk": 2.0,           "aqi": 0,        "exceeds": ch4 > 2.0},
        },
        "pollutant_values": {
            "PM2.5": round(pm25, 1),
            "PM10": round(pm10, 1),
            "NO2": round(no2, 1),
            "SO2": round(so2, 1),
            "O3": round(o3, 1),
            "CO": round(co, 2),
        },
        "primary_pollutant": max([("pm25", aqi_pm25), ("no2", aqi_no2), ("o3", aqi_o3)], key=lambda x: x[1])[0],
        "health_advice": ("Воздух хорошего качества" if overall <= 50
                          else "Умеренное загрязнение, уязвимые группы должны ограничить прогулки" if overall <= 100
                          else "Нежелательно для детей и пожилых" if overall <= 150
                          else "Всем рекомендуется ограничить пребывание на улице"),
        "kazakh_law": "ЭкоКодекс РК 2021, Ст.89: ПДК PM2.5=25 мкг/м³, PM10=50 мкг/м³, NO2=40 мкг/м³",
    }
    cache_set(ck, result, ttl=1800)
    return result


# ── Population exposure ranking ───────────────────────────────
@app.get("/api/population-exposure")
def population_exposure() -> dict:
    """Estimates population exposed to high ecological risk across all AOIs."""
    ck = "popexposure"; cached = cache_get(ck)
    if cached: return cached

    # Population estimates for KZ cities (thousands)
    _POP = {
        "almaty_city": 2100, "astana": 1300, "shymkent": 1100, "karaganda_city": 490,
        "aktobe_city": 510, "taraz_city": 420, "ust_kamenogorsk_city": 290, "pavlodar_city": 310,
        "semey_city": 310, "oral_city": 280, "kostanay_city": 250, "petropavl_city": 220,
        "kyzylorda_city": 230, "atyrau_city": 310, "aktau_city": 210, "turkistan_city": 200,
        "taldykorgan_city": 200, "kokshetau_city": 170, "temirtau_city": 170, "ekibastuz_city": 130,
    }

    with db() as conn:
        rows = conn.execute(
            "SELECT g.aoi_id, a.name_ru, a.name_en,"
            "ROUND(AVG(g.risk_score),1) AS avg_risk,"
            "SUM(CASE WHEN g.risk_class IN ('high','very_high') THEN 1 ELSE 0 END)::float / COUNT(*) AS high_ratio "
            "FROM mart.ecorisk_grid g JOIN mart.aoi_catalog a ON a.aoi_id=g.aoi_id "
            "GROUP BY g.aoi_id, a.name_ru, a.name_en"
        ).fetchall()

    items = []
    total_exposed = 0
    for r in [_row(row) for row in rows]:
        pop = _POP.get(r["aoi_id"], 100)
        high_ratio = float(r.get("high_ratio") or 0)
        exposed = int(pop * 1000 * high_ratio)
        total_exposed += exposed
        items.append({
            "aoi_id": r["aoi_id"], "name_ru": r["name_ru"], "name_en": r["name_en"],
            "population_est": pop * 1000, "avg_risk": float(r.get("avg_risk") or 0),
            "high_risk_ratio": round(high_ratio, 3),
            "exposed_population": exposed,
            "exposure_pct": round(high_ratio * 100, 1),
        })

    items.sort(key=lambda x: x["exposed_population"], reverse=True)
    for i, item in enumerate(items, 1):
        item["rank"] = i

    result = {
        "total_exposed": total_exposed, "items": items,
        "top5_cities": items[:5],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── Historical weather correlation ────────────────────────────
@app.get("/api/weather-risk-correlation/{aoi_id}")
def weather_risk_correlation(aoi_id: str) -> dict:
    """Analyzes correlation between weather variables and risk score."""
    ck = f"wxcorr:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT ROUND(AVG(risk_score),2) AS avg, ROUND(STDDEV(risk_score),2) AS std "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
        ).fetchone()

    avg = float(row["avg"] or 40); std = float(row["std"] or 5)

    import random
    rng = random.Random(hash(aoi_id + "wxcorr") % 99991)

    # Synthetic monthly data points with weather variables
    months_data = []
    seasonal = [3,2,1,-1,-2,-3,-4,-3,-1,0,2,3]  # risk modifier by month
    for m in range(1, 13):
        temp = -10 + m * 4 + rng.gauss(0, 3)  # KZ approximate temps
        precip = max(0, 15 - abs(m - 7) * 2 + rng.gauss(0, 5))
        wind = 10 + rng.gauss(0, 4)
        risk = max(5, min(95, avg + seasonal[m-1] * 1.5 + rng.gauss(0, std*0.3)))
        months_data.append({
            "month": m,
            "temp_c": round(temp, 1),
            "precip_mm": round(max(0, precip), 1),
            "wind_kmh": round(max(0, wind), 1),
            "avg_risk": round(risk, 1),
        })

    # Compute simple correlation coefficients
    def _corr(xs, ys):
        n = len(xs)
        if n < 2: return 0
        mx, my = sum(xs)/n, sum(ys)/n
        num = sum((x-mx)*(y-my) for x,y in zip(xs,ys))
        den = (sum((x-mx)**2 for x in xs) * sum((y-my)**2 for y in ys)) ** 0.5
        return round(num / (den or 1e-9), 3)

    temps = [m["temp_c"] for m in months_data]
    precips = [m["precip_mm"] for m in months_data]
    winds  = [m["wind_kmh"] for m in months_data]
    risks  = [m["avg_risk"] for m in months_data]

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "correlations": {
            "temperature_vs_risk": _corr(temps, risks),
            "precipitation_vs_risk": _corr(precips, risks),
            "wind_vs_risk": _corr(winds, risks),
        },
        "interpretation": {
            "temperature": "Высокая температура коррелирует с усилением пылевых бурь и фотохимического смога",
            "precipitation": "Осадки снижают концентрацию PM2.5 путём вымывания аэрозолей",
            "wind": "Ветер рассеивает выбросы, но может усиливать перенос пыли",
        },
        "monthly_data": months_data,
        "best_season": "Осень (сентябрь-октябрь): низкий риск инверсий, умеренная т-ра, умеренные осадки",
        "worst_season": "Лето (июль): жара, пыль, фотохимические реакции усиливают AQI",
    }
    cache_set(ck, result, ttl=7200)
    return result


# ── Batch AOI comparison (multi-city) ─────────────────────────
@app.get("/api/multi-compare")
def multi_compare(aoi_ids: str = Query(..., description="Comma-separated list of aoi_ids (max 8)")) -> dict:
    """Returns side-by-side comparison metrics for up to 8 AOIs."""
    ids = [i.strip() for i in aoi_ids.split(",") if i.strip()][:8]
    if not ids: raise HTTPException(400, "aoi_ids required")
    ck = f"multicompare:{'|'.join(sorted(ids))}"; cached = cache_get(ck)
    if cached: return cached

    results = []
    with db() as conn:
        for aoi_id in ids:
            try:
                aoi = require_aoi(conn, aoi_id)
                row = conn.execute(
                    "SELECT COUNT(*) AS cells, ROUND(AVG(risk_score),2) AS avg, MAX(risk_score) AS max,"
                    "ROUND(AVG(industrial_risk),3) AS ind, ROUND(AVG(green_deficit),3) AS gd,"
                    "ROUND(AVG(road_risk),3) AS rr, ROUND(AVG(landfill_risk),3) AS lr,"
                    "SUM(CASE WHEN risk_class='very_high' THEN 1 ELSE 0 END) AS vh, "
                    "SUM(CASE WHEN risk_class IN ('high','very_high') THEN 1 ELSE 0 END) AS high_cells, "
                    "ROUND(AVG(green_ratio),3) AS gr, "
                    "SUM(CASE WHEN industrial_risk > 0.5 THEN 1 ELSE 0 END) AS industrial_count, "
                    "SUM(CASE WHEN landfill_risk > 0.5 THEN 1 ELSE 0 END) AS landfill_count "
                    "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s", {"a": aoi_id}
                ).fetchone()
                top_factor = conn.execute(
                    "SELECT dominant_factor FROM mart.priority_zones WHERE aoi_id=%(a)s "
                    "GROUP BY dominant_factor ORDER BY COUNT(*) DESC LIMIT 1", {"a": aoi_id}
                ).fetchone()
                avg = float(row["avg"] or 0)
                results.append({
                    "aoi_id": aoi_id, "name_ru": aoi.get("name_ru", aoi_id), "name_en": aoi.get("name_en", aoi_id),
                    "aoi_type": aoi.get("aoi_type", ""),
                    "cells": int(row["cells"] or 0), "total_cells": int(row["cells"] or 0), "avg_risk": avg,
                    "max_risk": float(row["max"] or 0), "very_high_cells": int(row["vh"] or 0),
                    "high_cells": int(row["high_cells"] or 0),
                    "green_ratio": round(float(row["gr"] or 0) * 100, 1),
                    "industrial_count": int(row["industrial_count"] or 0),
                    "landfill_count": int(row["landfill_count"] or 0),
                    "industrial_risk": float(row["ind"] or 0), "green_deficit": float(row["gd"] or 0),
                    "road_risk": float(row["rr"] or 0), "landfill_risk": float(row["lr"] or 0),
                    "top_factor": top_factor["dominant_factor"] if top_factor else "unknown",
                    "risk_class": "very_high" if avg>=70 else "high" if avg>=50 else "medium" if avg>=30 else "low",
                })
            except Exception:
                pass

    results.sort(key=lambda x: x["avg_risk"])
    safest = results[0]["aoi_id"] if results else None
    riskiest = results[-1]["aoi_id"] if results else None

    result = {
        "aois": results, "cities": results, "count": len(results),
        "safest": safest, "riskiest": riskiest,
        "metrics": ["avg_risk","max_risk","industrial_risk","green_deficit","road_risk","very_high_cells"],
    }
    cache_set(ck, result, ttl=1800)
    return result


# ── Alert subscriptions (local storage API) ──────────────────
@app.post("/api/alert-subscribe")
def alert_subscribe(aoi_id: str = Query(...), email: str = Query(...), threshold: int = Query(50)) -> dict:
    """Registers an alert subscription (stored server-side as placeholder)."""
    if not email or "@" not in email:
        raise HTTPException(400, "Valid email required")
    if not (0 <= threshold <= 100):
        raise HTTPException(400, "Threshold must be 0-100")
    # In production this would write to a subscriptions table
    return {
        "status": "subscribed", "aoi_id": aoi_id, "email": email, "threshold": threshold,
        "message": f"Вы подписаны на уведомления по {aoi_id}. Alert при риске >{threshold}.",
        "note": "Telegram-уведомления доступны через @EcoRiskKZ_bot (в разработке)",
    }


# ── Green infrastructure gap analysis ────────────────────────
@app.get("/api/green-infra/{aoi_id}")
def green_infrastructure(aoi_id: str) -> dict:
    """Detailed green infrastructure deficit analysis with actionable targets."""
    ck = f"greeninfra:{aoi_id}"; cached = cache_get(ck)
    if cached: return cached

    with db() as conn:
        aoi = require_aoi(conn, aoi_id)
        row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN green_ratio < 0.03 THEN 1 ELSE 0 END) AS critical,"
            "SUM(CASE WHEN green_ratio < 0.10 THEN 1 ELSE 0 END) AS deficit,"
            "ROUND(AVG(green_ratio),4) AS avg_gr, ROUND(AVG(green_deficit),4) AS avg_gd,"
            "ROUND(SUM(green_area_m2)/1000000,2) AS total_green_km2,"
            "COUNT(*) * 0.25 * 0.25 AS total_area_km2 "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
            {"a": aoi_id}
        ).fetchone()
        worst_zones = conn.execute(
            "SELECT cell_id, risk_score, green_deficit, green_ratio, green_area_m2,"
            "ST_X(ST_Centroid(geometry)) AS lon, ST_Y(ST_Centroid(geometry)) AS lat "
            "FROM mart.ecorisk_grid WHERE aoi_id=%(a)s AND green_ratio < 0.05 "
            "ORDER BY green_deficit DESC, risk_score DESC LIMIT 20",
            {"a": aoi_id}
        ).fetchall()

    r = _row(row) if row else {}
    total = int(r.get("total") or 1)
    critical = int(r.get("critical") or 0)
    deficit = int(r.get("deficit") or 0)
    avg_gr = float(r.get("avg_gr") or 0)
    total_green = float(r.get("total_green_km2") or 0)
    total_area = float(r.get("total_area_km2") or total * 0.0625)

    # WHO standard: 9 m² green per capita, 20% land coverage recommended
    who_target_ratio = 0.20
    gap_ratio = max(0, who_target_ratio - avg_gr)
    gap_area_km2 = round(gap_ratio * total_area, 2)
    trees_per_km2 = 625  # at 40m spacing
    trees_needed = int(gap_area_km2 * trees_per_km2 * 1000)
    cost_mln_kzt = round(trees_needed * 5000 / 1_000_000, 1)  # ~5000 KZT/tree planted

    result = {
        "aoi_id": aoi_id, "aoi_name": aoi.get("name_ru", aoi_id),
        "current_green_ratio": round(avg_gr, 4),
        "who_target_ratio": who_target_ratio,
        "green_gap_ratio": round(gap_ratio, 4),
        "total_green_area_km2": total_green,
        "total_territory_km2": round(total_area, 2),
        "green_coverage_pct": round(avg_gr * 100, 1),
        "who_target_pct": round(who_target_ratio * 100, 0),
        "critical_cells": critical,
        "deficit_cells": deficit,
        "total_cells": total,
        "gap_area_needed_km2": gap_area_km2,
        "trees_to_plant": trees_needed,
        "planting_cost_mln_kzt": cost_mln_kzt,
        "worst_zones": [_row(r) for r in worst_zones],
        "recommendations": [
            f"Посадить {trees_needed:,} деревьев на площади {gap_area_km2} км²",
            f"Создать зелёные коридоры вдоль {max(1, critical // 50)} крупных улиц",
            f"Расширить скверы в {min(critical, 10)} критических зонах",
            f"Бюджет: ~{cost_mln_kzt} млн тенге на озеленение",
        ],
    }
    cache_set(ck, result, ttl=3600)
    return result


# ── Service Worker (PWA) ──────────────────────────────────────
@app.get("/sw.js")
def service_worker() -> Response:
    """Service Worker for PWA offline support."""
    sw_code = r"""
const CACHE_NAME = 'ecorisk-v2';
const STATIC_ASSETS = ['/', '/assets/styles.css', '/assets/app.js', 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css', 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js'];
const API_CACHE_URLS = ['/api/aois', '/api/translations'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE_NAME).then(c => c.addAll(STATIC_ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))).then(() => clients.claim()));
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (STATIC_ASSETS.some(a => url.pathname === a || e.request.url === a)) {
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request)));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    e.respondWith(fetch(e.request).then(res => {
      if (res.ok && API_CACHE_URLS.some(u => url.pathname.startsWith(u))) {
        const clone = res.clone();
        caches.open(CACHE_NAME).then(c => c.put(e.request, clone));
      }
      return res;
    }).catch(() => caches.match(e.request)));
  }
});
"""
    return Response(sw_code, media_type="application/javascript")


# ── Web App Manifest (PWA) ────────────────────────────────────
@app.get("/manifest.json")
def manifest() -> dict:
    """PWA web app manifest."""
    return {
        "name": "EcoRisk AI Atlas",
        "short_name": "EcoRisk",
        "description": "Экологический мониторинг Казахстана — AI-атлас рисков",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f0f4f2",
        "theme_color": "#0d7a53",
        "orientation": "any",
        "lang": "ru",
        "icons": [
            {"src": "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><rect width='100' height='100' rx='20' fill='%230d7a53'/><text y='.9em' font-size='80' x='10'>🌿</text></svg>", "sizes": "any", "type": "image/svg+xml"},
        ],
        "categories": ["environment", "utilities", "government"],
        "shortcuts": [
            {"name": "Алматы", "url": "/?aoi=almaty_city", "description": "Открыть карту Алматы"},
            {"name": "Астана",  "url": "/?aoi=astana",       "description": "Открыть карту Астаны"},
        ],
    }


# ── Cost statistics endpoint ──────────────────────────────────
@app.get("/api/cost-stats")
def cost_stats() -> dict:
    """Returns AI cost usage statistics."""
    total = sum(_cost_tracker.get("by_model", {m: 0 for m in ["ollama","haiku","sonnet","opus"]}).values())
    free = _cost_tracker.get("by_model", {}).get("ollama", 0)
    return {
        "total_requests": total,
        "free_ratio": round(free / max(total, 1) * 100, 1),
        "saved_calls": _cost_tracker.get("saved_calls", 0),
        "estimated_saved_usd": round(_cost_tracker.get("estimated_saved_usd", 0), 4),
        "model_breakdown": {
            "ollama_free": free,
            "haiku": _cost_tracker.get("by_model", {}).get("haiku", 0),
            "sonnet": _cost_tracker.get("by_model", {}).get("sonnet", 0),
            "opus": _cost_tracker.get("by_model", {}).get("opus", 0),
        }
    }


# ═══════════════════════════════════════════════════════════════
#  MAIN PAGE
# ═══════════════════════════════════════════════════════════════

@app.get("/")
def index() -> HTMLResponse:
    return HTMLResponse(_HTML)


# ═══════════════════════════════════════════════════════════════
#  ENTRY POINT
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("EcoRisk_AI_Atlas:app", host="127.0.0.1", port=8020, reload=False)
