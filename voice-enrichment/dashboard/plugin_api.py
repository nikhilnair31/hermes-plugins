"""Voice Enrichment - backend routes for the desktop plugin.

Toggles the STT prosody enrichment chain on nitro (loopback, no auth):
- master enrichment switch: POST http://127.0.0.1:5100/debug/prosody
  {"enabled": bool} - persisted by the router (prosody_state.json).
- tagger components: POST http://127.0.0.1:5103/debug/components
  {"emotion": bool, "events": bool} - persisted by the tagger
  (component_state.json), no restart needed.

Mounted at /api/plugins/voice-enrichment/ by the Hermes dashboard.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter
from pydantic import BaseModel

log = logging.getLogger(__name__)

router = APIRouter()

ROUTER_URL = os.environ.get("VOICE_ROUTER_URL", "http://127.0.0.1:5100")
# Empty = derive the tagger from the router's own published prosody URL, so the
# address follows the router config and cannot drift when the tagger moves host
# (it moved from nitro:5103 to Doom:42981, which broke Mood + Sounds silently).
TAGGER_URL = os.environ.get("PROSODY_TAGGER_URL", "")


def _call(url: str, payload: dict | None = None, timeout: int = 4) -> dict:
    """GET (payload None) or POST JSON; parsed dict, or {"error": ...}."""
    try:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method="POST" if payload is not None else "GET",
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:140]}


def tagger_url() -> str:
    """Tagger base URL: the router's prosody URL minus the path, or the env override."""
    if TAGGER_URL:
        return TAGGER_URL.rstrip("/")
    health = _call(f"{ROUTER_URL}/health")
    base = (health.get("prosody") or {}).get("url", "") or ""
    base = base.rstrip("/")
    for suffix in ("/v1/prosody", "/prosody"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


async def state() -> dict:
    """Aggregate enrichment state from the router and the tagger."""
    rt = _call(f"{ROUTER_URL}/debug/prosody")
    tg_base = tagger_url()
    tg = (
        _call(f"{tg_base}/debug/components")
        if tg_base
        else {"error": "tagger url not published by the router"}
    )
    errors = {
        name: d["error"]
        for name, d in (("router", rt), ("tagger", tg))
        if "error" in d
    }
    return {
        "ok": not errors,
        "enrichment": bool(rt.get("prosody", {}).get("enabled", False)),
        "emotion": bool(tg.get("components", {}).get("emotion", False)),
        "events": bool(tg.get("components", {}).get("events", False)),
        "errors": errors,
    }


@router.get("/state")
async def get_state() -> dict:
    return await state()


class ToggleBody(BaseModel):
    target: str  # enrichment | emotion | events
    enabled: bool


@router.post("/toggle")
async def toggle(body: ToggleBody) -> dict:
    if body.target == "enrichment":
        rt = _call(f"{ROUTER_URL}/debug/prosody", {"enabled": body.enabled})
        if "error" in rt:
            return {"ok": False, "error": rt["error"]}
    elif body.target in ("emotion", "events"):
        tg_base = tagger_url()
        if not tg_base:
            return {"ok": False, "error": "tagger url not published by the router"}
        tg = _call(f"{tg_base}/debug/components", {body.target: body.enabled})
        if "error" in tg:
            return {"ok": False, "error": tg["error"]}
    else:
        return {"ok": False, "error": f"unknown target: {body.target}"}
    return await state()


# --------------------------------------------------------------- engine health
# One quick ping per STT/TTS engine, both hosts, so the panel can name which
# engine answers and which model it serves. Doom addresses come from the
# router's own peer candidates (they move when Doom switches IP or OS); the
# nitro engines are localhost, so their addresses are env-overridable here.

NITRO_STT_URL = os.environ.get("VOICE_NITRO_STT_URL", "http://127.0.0.1:5106")
NITRO_STT_UNIT = os.environ.get("VOICE_NITRO_STT_UNIT", "redux-stt")
NITRO_TTS_HOST = os.environ.get("VOICE_NITRO_TTS_HOST", "127.0.0.1")
NITRO_TTS_PORT = int(os.environ.get("VOICE_NITRO_TTS_PORT", "10201"))
# Wyoming has no HTTP /health, so a TCP connect is the liveness test. The model
# name comes from the model dir's config.json, not from a hardcoded string.
LEOKANI_CONFIG = os.environ.get(
    "VOICE_NITRO_TTS_CONFIG",
    "/mnt/storage/dockge/stacks/voice-router/leokani45/config.json",
)
SYSTEMCTL = shutil.which("systemctl") or "/usr/bin/systemctl"
ENGINE_TTL = 8.0  # seconds; reopening the popover reuses a fresh-enough answer

_engine_lock = threading.Lock()
_engine_cache: dict = {"at": 0.0, "data": None}


def _trim_model(name: str) -> str:
    """Bare model name: last path segment, model-file extension dropped."""
    name = str(name).strip().replace("\\", "/").rsplit("/", 1)[-1]
    for ext in (".gguf", ".onnx", ".bin", ".pt", ".safetensors"):
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return name


def _probe_http(base: str, timeout: float = 2.0) -> dict:
    url = base.rstrip("/") + "/health"
    start = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            raw = r.read(8192).decode(errors="replace")
    except Exception as exc:  # noqa: BLE001
        return {"up": False, "error": f"{type(exc).__name__}: {exc}"[:110]}
    ms = int((time.monotonic() - start) * 1000)
    try:
        body = json.loads(raw or "{}")
    except ValueError:
        body = {}
    return {"up": True, "ms": ms, "body": body if isinstance(body, dict) else {}}


def _probe_tcp(host: str, port: int, timeout: float = 1.5) -> dict:
    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError as exc:
        return {"up": False, "error": f"{type(exc).__name__}: {exc}"[:110]}
    return {"up": True, "ms": int((time.monotonic() - start) * 1000), "body": {}}


def _unit_env(unit: str) -> dict:
    """The unit process's own environment - the live model id, not a guess."""
    try:
        pid = subprocess.run(
            [SYSTEMCTL, "show", "-p", "MainPID", "--value", unit],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip()
        if not pid or pid == "0":
            return {}
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read().decode(errors="replace")
        return dict(kv.split("=", 1) for kv in raw.split("\0") if "=" in kv)
    except Exception:  # noqa: BLE001
        return {}


def _leokani_model() -> str:
    try:
        with open(LEOKANI_CONFIG) as f:
            name = json.load(f).get("name")
        if name:
            return str(name)
    except Exception:  # noqa: BLE001
        pass
    return "leokani-tts"


def _model_of(body: dict) -> str:
    for key in ("model", "model_name", "modelName", "engine_model"):
        val = body.get(key)
        if isinstance(val, str) and val.strip():
            return _trim_model(val)
    return ""


def _collect_engines() -> dict:
    health = _call(f"{ROUTER_URL}/health", timeout=3)
    router_up = "error" not in health
    peers = health.get("peers") or {}

    # (host, kind, target, probe) - one entry per candidate address.
    jobs: list = []
    for kind in ("stt", "tts"):
        bases = []
        for url in ((peers.get(kind) or {}).get("candidates") or []):
            base = str(url).rsplit("/v1/", 1)[0].rstrip("/")
            if base and base not in bases:
                bases.append(base)
        for base in bases:
            jobs.append(("doom", kind, base, lambda base=base: _probe_http(base)))
    jobs.append(("nitro", "stt", NITRO_STT_URL,
                 lambda: _probe_http(NITRO_STT_URL)))
    jobs.append(("nitro", "tts", f"{NITRO_TTS_HOST}:{NITRO_TTS_PORT}",
                 lambda: _probe_tcp(NITRO_TTS_HOST, NITRO_TTS_PORT)))

    probes = {}
    if jobs:
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {pool.submit(job[3]): (job[0], job[1], job[2]) for job in jobs}
            for fut, key in futures.items():
                try:
                    probes[key] = fut.result(timeout=6)
                except Exception as exc:  # noqa: BLE001
                    probes[key] = {"up": False, "error": f"{type(exc).__name__}"}

    redux_env = _unit_env(NITRO_STT_UNIT)
    leokani_name = _leokani_model()

    # Collapse the candidates of one host+kind into one row: up if any address
    # answers, and the model of the first address that answers.
    rows = []
    for kind in ("stt", "tts"):
        for host in ("doom", "nitro"):
            targets = [k[2] for k in probes if k[0] == host and k[1] == kind]
            if not targets:
                continue
            targets.sort()
            results = [(t, probes[(host, kind, t)]) for t in targets]
            good = [(t, r) for t, r in results if r.get("up")]
            first = good[0] if good else results[0]
            target, res = first
            body = res.get("body") or {}
            model = _model_of(body)
            engine = ""
            if host == "nitro" and kind == "stt":
                model = model or _trim_model(redux_env.get("REDUX_MODEL", "")
                                             or "moondream/parakeet-redux")
                engine = "cuda" if redux_env.get("STT_DEVICE", "").lower() == "cuda" else ""
                if body.get("model_loaded") is False:
                    engine = (engine + " cold").strip()
            elif host == "nitro" and kind == "tts":
                model = model or leokani_name
                engine = "wyoming"
            else:
                engine = str(body.get("engine") or "").strip()
                if kind == "tts" and not model:
                    model = engine or "audio.cpp"
            rows.append({
                "host": host,
                "kind": kind,
                "up": bool(good),
                "model": model or None,
                "engine": engine or None,
                "target": target,
                "targets": targets,
                "ms": res.get("ms"),
                "error": None if good else (res.get("error") or "no answer"),
            })
    return {
        "router_up": router_up,
        "router_error": None if router_up else str(health.get("error"))[:110],
        "engines": rows,
        "checked_at": int(time.time()),
    }


def _engines_cached() -> dict:
    now = time.monotonic()
    with _engine_lock:
        if _engine_cache["data"] is not None and now - _engine_cache["at"] < ENGINE_TTL:
            return _engine_cache["data"]
    data = _collect_engines()
    with _engine_lock:
        _engine_cache["data"] = data
        _engine_cache["at"] = now
    return data


@router.get("/engines")
async def engines() -> dict:
    """Quick ping of both hosts' STT and TTS engines, with their model ids."""
    return await asyncio.to_thread(_engines_cached)