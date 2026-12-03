"""Fire TV remote - backend routes for the desktop plugin.

Proxies Home Assistant media_player services for the living-room Fire TV.
Mounted at /api/plugins/tv-remote/ by the Hermes dashboard.

Scope (v5): transport keys (play/pause, stop, volume, mute, next, prev),
Back/Home via ADB keyevents, power on/off (standby via the HA media_player,
wake via MENU + HOME ADB keyevents - the sequence verified on this TV),
app launches (Stremio / SmartTube), and a playback-progress sensor: live position is computed with the
Android playback math (position_at_last_event + speed * elapsed since
`updated`), duration is resolved from the video title via yt-dlp, and
the result is exposed as a percent + label for the desktop UI and for
Home Assistant command_line sensors. Seek (v4): a click on the desktop
progress bar maps to a fraction of the duration; this build exposes no
seekTo hook over ADB, so the jump is a burst of DPAD left/right
keyevents with a self-calibrating step. Volume (v4): POST /volume sets
the level with VOLUME keyevents (one probe press learns units per press,
then a burst + verify); GET /volume reads the current level from settings
(Fire TV scale 0-100).

Cast (v5): push a video from the PC to the TV. POST /cast takes a
YouTube watch URL or a Stremio detail URL; POST /cast-now grabs the
PC's CURRENT playing video from the media bridge (MPRIS over busctl on
the PC - Zen/Chromium publish the playing tab URL, so no browser
extension is needed) and casts that; GET /grab just shows what the PC
is playing. Real casts run firetv.py link-smarttube / link-stremio as a
background job (wake TV + deep link + verify can take ~2 min), so
callers poll GET /cast-status?job=. dry_run parses and builds the deep
link but never touches the TV.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from urllib.parse import quote, unquote
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

log = logging.getLogger(__name__)

router = APIRouter()

HASS_URL = os.environ.get("HASS_URL", "http://100.124.34.102:8123")
FIRETV_ENTITY = os.environ.get("FIRETV_ENTITY", "media_player.fire_tv")
TV_PLUG_ENTITY = os.environ.get("TV_PLUG_ENTITY", "switch.tv_plug")  # hard-cut lever; /power does not use it
ADB_HOST = os.environ.get("FIRETV_ADB_HOST", "192.168.1.186:5555")


def _resolve_adb() -> str:
    """Absolute adb path.

    The dashboard runs under systemd, whose PATH does NOT include the Android
    SDK platform-tools, so a bare "adb" raised FileNotFoundError, got swallowed
    by the except in _adb_shell/_adb_direct, and every ADB-backed button
    (app launch, wake, progress, volume) failed with no visible reason.
    """
    env = os.environ.get("ADB_BIN")
    if env and Path(env).is_file():
        return env
    found = shutil.which("adb")
    if found:
        return found
    for cand in (
        "/usr/local/bin/adb",
        str(Path.home() / "Android/Sdk/platform-tools/adb"),
        "/usr/bin/adb",
    ):
        if Path(cand).is_file():
            return cand
    return "adb"


ADB_BIN = _resolve_adb()
YTDLP_BIN = os.environ.get("YTDLP_BIN", "/home/nikhil/.local/bin/yt-dlp")
STATE_FILE = Path(__file__).resolve().parent.parent / "tv-remote-state.json"


def _token() -> str:
    tok = os.environ.get("HASS_TOKEN", "")
    if tok:
        return tok
    env_file = Path.home() / ".hermes" / ".env"
    try:
        for line in env_file.read_text().splitlines():
            if line.startswith("HASS_TOKEN="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def _ha(path: str, payload: dict | None = None, timeout: int = 10) -> tuple[int, Any]:
    """Call HA REST. payload=None -> GET, else POST service call."""
    url = f"{HASS_URL}{path}"
    headers = {"Authorization": f"Bearer {_token()}"}
    if payload is None:
        req = urllib.request.Request(url, headers=headers)
    else:
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(), headers=headers, method="POST"
        )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode() or "{}"
            return resp.status, (json.loads(body) if body else {})
    except Exception as exc:  # noqa: BLE001 - surface to UI, never crash the route
        code = getattr(exc, "code", 0)
        return (code or 0), {"error": str(exc)}


def _media_service(service: str, extra: dict | None = None) -> dict:
    payload = {"entity_id": FIRETV_ENTITY, **(extra or {})}
    status, data = _ha_call_service(service, payload)
    # HA returns a LIST of changed entity states on success, or a dict with
    # {"error": ...} on failure - handle both shapes.
    err = data.get("error") if isinstance(data, dict) else None
    ok = status == 200 and not err
    out: dict = {"ok": ok, "status": status}
    if err:
        out["error"] = str(err)
    return out


def _ha_call_service(service: str, payload: dict) -> tuple[int, Any]:
    return _ha(f"/api/services/media_player/{service}", payload, timeout=15)


def _adb_shell(command: str, timeout: int = 8) -> str:
    """Read-only ADB dump through the server's own adb (no key presses)."""
    try:
        out = subprocess.run(
            [ADB_BIN, "-s", ADB_HOST, "shell", command],
            capture_output=True, text=True, timeout=timeout,
        )
        return out.stdout or ""
    except Exception:  # noqa: BLE001 - probing must never raise
        return ""


# --- flags ---------------------------------------------------------------


def _read_flags() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except OSError:
        return {}


def _write_flags(flags: dict) -> None:
    STATE_FILE.write_text(json.dumps(flags))


@router.get("/flags")
async def flags() -> dict:
    f = _read_flags()
    return {"powerAllow": bool(f.get("powerAllow"))}


@router.post("/flags")
async def set_flags(body: dict) -> dict:
    f = _read_flags()
    if isinstance(body.get("power"), bool):
        f["powerAllow"] = body["power"]
    _write_flags(f)
    return {"ok": True, "powerAllow": bool(f.get("powerAllow"))}


# --- state ---------------------------------------------------------------


@router.get("/state")
async def state() -> dict:
    status, data = _ha(f"/api/states/{FIRETV_ENTITY}", timeout=8)
    if status != 200 or not isinstance(data, dict) or "entity_id" not in data:
        return {"ok": False, "offline": True, "status": status}
    attrs = data.get("attributes", {})
    out = {
        "ok": True,
        "state": data.get("state", "unknown"),
        "app": attrs.get("app_name") or attrs.get("app_id") or "",
        "title": attrs.get("media_title") or "",
        "volume": attrs.get("volume_level"),
        "muted": attrs.get("is_volume_muted"),
    }
    # HA lies 'idle' for apps that hide media metadata - cross-check via the
    # progress reader (read-only ADB dumps) when the integration shows idle.
    if out["state"] in ("idle", "unknown", "off", "standby"):
        try:
            probe = _read_progress()
        except Exception:  # noqa: BLE001
            probe = None
        if probe and probe.get("ok"):
            out["state"] = ("playing" if probe.get("playing")
                            else "paused" if probe.get("paused") else out["state"])
            out["app"] = probe.get("app") or out["app"]
            out["title"] = probe.get("title") or out["title"]
            out["via_adb"] = True
    return out


# --- playback progress (ADB dumps + yt-dlp duration) ----------------------

ADB_KEY = {
    # Android KEYCODEs - deterministic on Fire TV (verified in fire-tv-control skill)
    "home": 3,
    "back": 4,
    "vol_up": 24,
    "vol_down": 25,
    "play_pause": 126,  # PLAY
    "pause": 127,  # PAUSE
    "play": 126,
    "stop": 86,
    "next": 87,
    "prev": 88,
    "mute": 164,
    # D-pad + select: the exact keycodes the physical remote sends.
    "dpad_up": 19,
    "dpad_down": 20,
    "dpad_left": 21,
    "dpad_right": 22,
    "select": 23,
}

# Navigation keys go straight at the TV in one adb call, so a held direction
# keeps up with the UI (the seek path already sends DPAD keys this way).
DPAD_KEYS = {k: ADB_KEY[k] for k in ("dpad_up", "dpad_down", "dpad_left", "dpad_right", "select")}

MEDIA_SERVICES = {
    "play_pause": "media_play_pause",
    "next": "media_next_track",
    "prev": "media_previous_track",
    "stop": "media_stop",
}

LAUNCH_APPS = {
    "launch_stremio": ("com.stremio.one", "Stremio"),
    "launch_smarttube": ("org.smarttube.stable", "SmartTube"),
}

# Settings has no launcher entry point, and the plain
# `android.settings.SETTINGS` intent opens Android's "Complete action using"
# chooser on a Fire TV: three handlers exist (Amazon's real settings, a
# compliance dummy, and a sideloaded launcher-manager helper). So the target
# component is queried from the device and started directly; these are the
# fallbacks when the query comes back empty.
SETTINGS_FALLBACKS = [
    "com.amazon.tv.launcher/.ui.SettingsActivity",
    "com.amazon.tv.launcher/.ui.MainSettingsActivity",
]


def _query_settings_components() -> list[str]:
    """Activities that handle the SETTINGS intent, Amazon first, dummies last."""
    out = _adb_shell(
        "cmd package query-activities --brief -a android.settings.SETTINGS", timeout=10
    )
    found = re.findall(r"\b([\w.]+\/[\w.$]+)\b", out or "")

    def rank(component: str) -> int:
        pkg, _, act = component.partition("/")
        score = 0 if pkg.startswith("com.amazon") else 2
        if "dummy" in act.lower() or "compliance" in act.lower():
            score += 4
        return score

    return sorted(dict.fromkeys(found), key=rank)


class PressBody(BaseModel):
    action: str


_PROG_CACHE: dict = {"at": 0.0, "data": None}
_DUR_CACHE: dict = {}
_PROG_TTL = 4.0  # seconds - the desktop chip polls every 5s


def _parse_time_hms(text: str) -> int | None:
    """'17:29' or '1:02:33' -> seconds."""
    parts = text.strip().split(":")
    if not all(p.isdigit() for p in parts):
        return None
    secs = 0
    for p in parts:
        secs = secs * 60 + int(p)
    return secs


def _resolve_duration(title: str, channel: str) -> int | None:
    """Resolve video duration via yt-dlp title search. Cached per title."""
    if not title:
        return None
    key = f"{title}|{channel}"
    if key in _DUR_CACHE:
        return _DUR_CACHE[key]
    try:
        out = subprocess.run(
            [YTDLP_BIN, "--no-warnings", "--flat-playlist", "--get-duration",
             f"ytsearch1:{title} {channel}".strip()],
            capture_output=True, text=True, timeout=25,
        )
        dur = _parse_time_hms((out.stdout or "").strip().splitlines()[-1]) if out.stdout.strip() else None
    except Exception:  # noqa: BLE001
        dur = None
    _DUR_CACHE[key] = dur if dur else None
    return _DUR_CACHE[key]


CAST_STATE = "/home/nikhil/Projects/firetv-cast/now_playing.json"


def _casted_video_id() -> str | None:
    """Video ID of the last video casted via Ctrl+Shift+A (firetv-cast)."""
    try:
        import json as _json
        st = _json.load(open(CAST_STATE))
        # stale if casted more than 24h ago
        import time as _t
        if _t.time() - st.get("casted_at", 0) > 86400:
            return None
        return st.get("video_id")
    except Exception:  # noqa: BLE001
        return None


def _resolve_duration_by_id(vid: str) -> int | None:
    """Exact duration via yt-dlp from the video ID. Cached forever per ID."""
    if not vid:
        return None
    key = f"id:{vid}"
    if key in _DUR_CACHE:
        return _DUR_CACHE[key]
    try:
        out = subprocess.run(
            [YTDLP_BIN, "--no-warnings", "--flat-playlist", "--print", "%(duration)s",
             f"https://www.youtube.com/watch?v={vid}"],
            capture_output=True, text=True, timeout=25,
        )
        val = (out.stdout or "").strip().splitlines()
        dur = int(float(val[-1])) if val and val[-1] not in ("", "NA", "None") else None
    except Exception:  # noqa: BLE001
        dur = None
    _DUR_CACHE[key] = dur
    return dur


def _read_progress() -> dict:
    """One read-only ADB round trip -> live playback percent.

    live position = position_at_last_event + speed * (uptime - updated)
    (Android's own formula; SmartTube updates `position` only on
    pause/seek/play events, so we advance it ourselves).
    """
    # one adb round trip: uptime, media sessions, focused window
    sess = _adb_shell(
        "cat /proc/uptime; dumpsys media_session; dumpsys window | grep mCurrentFocus",
        timeout=12,
    )
    if not sess:
        return {"ok": False}

    uptime_ms = None
    m = re.search(r"([\d.]+)\s+", sess)
    if m:
        uptime_ms = int(float(m.group(1)) * 1000)

    app = ""
    mf = re.search(r"mCurrentFocus=Window\{[^\n]*u0\s+([\w.]+)/", sess)
    if mf:
        app = mf.group(1)

    # take the ACTIVE session (SmartTube marks itself active=true)
    block = ""
    m = re.search(r"package=org\.smarttube[\s\S]*?(?=\n    \w|\nAudio playback|$)", sess)
    if m:
        block = m.group(0)

    state_code, position, updated, speed = None, None, None, 1.0
    m = re.search(r"state=PlaybackState \{state=(\d+), position=(\d+), buffered position=\d+, speed=([\d.]+), updated=(\d+)", block or sess)
    if m:
        state_code = int(m.group(1))
        position = int(m.group(2))
        speed = float(m.group(3))
        updated = int(m.group(4))

    title = channel = ""
    m = re.search(r"metadata: size=\d+, description=([^,\n]*),\s*([^,\n]*),\s*([^,\n]*)", block or sess)
    if m:
        title = m.group(1).strip()
        channel = m.group(2).strip()
        for bad in ("null", ""):
            if title.lower() == bad:
                title = ""
            if channel.lower() == bad:
                channel = ""

    if state_code is None:
        return {"ok": False}

    playing = state_code == 3
    paused = state_code in (2, 8)  # 2 = PAUSED (live-verified); 8 kept for older observations
    live_ms = position or 0
    if playing and speed and uptime_ms and updated:
        live_ms += int(speed * max(0, uptime_ms - updated))

    dur = _resolve_duration(title, channel)
    if dur is None:
        # casted via Ctrl+Shift+A? firetv-cast recorded the video ID - exact
        # duration from yt-dlp, no TV interaction at all.
        dur = _resolve_duration_by_id(_casted_video_id())
    percent = None
    if dur:
        percent = max(0.0, min(100.0, live_ms / 1000 / dur * 100))

    return {
        "ok": True,
        "playing": playing,
        "paused": paused,
        "state_code": state_code,
        "app": app,
        "title": title or None,
        "channel": channel or None,
        "position_sec": int(live_ms / 1000),
        "duration_sec": dur,
        "percent": round(percent, 1) if percent is not None else None,
        "remaining_min": round((dur - live_ms / 1000) / 60, 1) if dur else None,
    }


@router.get("/progress")
async def progress() -> dict:
    now = time.time()
    if _PROG_CACHE["data"] and now - _PROG_CACHE["at"] < _PROG_TTL:
        return _PROG_CACHE["data"]
    try:
        out = _read_progress()
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "error": str(exc)[:120]}
    _PROG_CACHE.update(at=now, data=out)
    return out


@router.post("/press")
async def press(body: PressBody) -> dict:
    action = body.action

    # Back/Home: real remote keys, sent as ADB keyevents through HA.
    if action in ("back", "home"):
        return _adb_keyevent(ADB_KEY[action])

    # D-pad + select: direct ADB keyevents, one round trip per press.
    if action in DPAD_KEYS:
        if not _send_keys(DPAD_KEYS[action], 1):
            return {"ok": False, "error": "d-pad key refused - is the TV awake?"}
        return {"ok": True}

    # Volume + mute: ADB keyevents (HA's volume_mute service 500s on Fire TV;
    # keycode 164 toggles mute on the TV itself).
    if action in ("vol_up", "vol_down", "mute"):
        return _adb_keyevent(ADB_KEY[action])

    # Transport: HA media services (integration maps them to adb keys itself).
    if action in MEDIA_SERVICES:
        return _media_service(MEDIA_SERVICES[action])

    # App launches: monkey via direct ADB (wakes the TV first if needed).
    if action in LAUNCH_APPS:
        pkg, label = LAUNCH_APPS[action]
        return await _launch_app(pkg, label)

    # Exact-component launches (Settings has no launcher entry point).
    if action == "launch_settings":
        if _wakefulness() != "Awake":
            res = await _wake_tv()
            if not res.get("woke"):
                return {"ok": False, "error": res.get("error", "TV unreachable - cannot launch")}
        components = _query_settings_components() or SETTINGS_FALLBACKS
        for component in components:
            if _adb_direct(["shell", "am", "start", "-n", component], timeout=15):
                return {"ok": True, "detail": f"Opening {component}"}
        return {"ok": False, "error": "launch failed - is the TV awake?"}

    return {"ok": False, "error": f"unknown action: {action}"}


def _adb_keyevent(keycode: int) -> dict:
    """Send a keyevent via the androidtv integration (read-through response)."""
    status, data = _ha(
        "/api/services/androidtv/adb_command",
        {"entity_id": FIRETV_ENTITY, "command": f"input keyevent {keycode}"},
        timeout=15,
    )
    if status != 200:
        return {"ok": False, "status": status, "error": "adb_command failed (TV awake?)"}
    resp = ""
    if isinstance(data, list) and data:
        resp = str(data[0].get("response", data[0])) if isinstance(data[0], dict) else str(data[0])
    return {"ok": True, "response": resp[:200]}


# --- seek (click a spot on the progress bar -> jump there) ----------------
# This build exposes no seekTo hook over ADB (`cmd media_session` ships only
# play/pause/next/previous), so a seek is a burst of DPAD key events - the
# same left/right jumps the physical remote makes. The step size is
# app-configurable (SmartTube: 5-60 s), so the loop measures the real step
# from the first burst and self-corrects; it re-reads the position between
# bursts and lands within ~2.5 s. Duration comes from the session (yt-dlp /
# cast record) or, on a user-clicked seek only, from the on-screen overlay
# that DPAD_DOWN reveals - DPAD_DOWN never seeks or pauses on SmartTube.

KEY_RIGHT = 22  # KEYCODE_DPAD_RIGHT - seek forward
KEY_LEFT = 21   # KEYCODE_DPAD_LEFT - seek back
KEY_DOWN = 20   # KEYCODE_DPAD_DOWN - player overlay, no seek

_SEEK_TOL = 2.5            # "close enough", seconds
_SEEK_STEP_DEFAULT = 10.0  # fallback sec/press until measured
_SEEK_MAX_BURST = 80       # key codes per adb call
_SEEK_MAX_TOTAL = 600      # presses per request, hard cap
_SEEK_STEPS: dict[str, float] = {}  # app pkg -> measured seconds per press
_SEEK_LOCK = threading.Lock()
_OVERLAY_DUR: dict = {"at": 0.0, "dur": None, "pos": None}


class SeekBody(BaseModel):
    fraction: float | None = None      # 0..1 of the duration
    position_sec: float | None = None  # absolute seconds
    dry_run: bool = False


def _send_keys(keycode: int, presses: int) -> bool:
    """N key events in ONE adb call; `input` waits for each event to finish
    before sending the next, so none get dropped."""
    cmd = "input keyevent " + " ".join([str(keycode)] * presses)
    return _adb_direct(["shell", cmd], timeout=int(10 + presses * 0.2))


def _probe_duration_overlay(pos_hint: float) -> int | None:
    """Show the player overlay (DPAD_DOWN - inert on SmartTube) and read the
    total time from its text nodes. User-triggered seeks only."""
    if not _send_keys(KEY_DOWN, 1):
        return None
    time.sleep(0.8)
    for _ in range(3):
        xml = _adb_shell(
            "uiautomator dump /sdcard/seek.xml >/dev/null 2>&1; cat /sdcard/seek.xml",
            timeout=14,
        )
        if xml and "text=" in xml:
            cands: list[int] = []
            for t in re.findall(r'text="([^"]+)"', xml):
                for tok in re.findall(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", t):
                    secs = _parse_time_hms(tok)
                    if secs and secs > pos_hint + 5 and secs <= 12 * 3600:
                        cands.append(secs)
            if cands:
                dur = max(cands)
                _OVERLAY_DUR.update(at=time.time(), dur=dur, pos=pos_hint)
                return dur
        time.sleep(0.5)
    return None


def _do_seek(body: SeekBody) -> dict:
    """Blocking worker - adb round trips take seconds, so the route runs it
    on a thread; the lock keeps two clicks from fighting."""
    if not _SEEK_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "A seek is already running"}
    try:
        return _seek_locked(body)
    finally:
        _SEEK_LOCK.release()


def _seek_locked(body: SeekBody) -> dict:
    prog = _read_progress()
    if not prog.get("ok"):
        return {"ok": False, "error": "No active playback session on the TV"}
    pos0 = float(prog.get("position_sec") or 0)
    app = prog.get("app") or ""
    dur = prog.get("duration_sec")
    dur_src = "session" if dur else None

    if dur is None:
        c = _OVERLAY_DUR
        if (c["dur"] and time.time() - c["at"] < 3 * 3600
                and pos0 <= c["dur"] + 5 and pos0 >= (c["pos"] or 0) - 30):
            dur, dur_src = c["dur"], "overlay-cache"

    if body.fraction is not None:
        frac = min(1.0, max(0.0, float(body.fraction)))
        if dur is None:
            if body.dry_run:
                return {"ok": True, "dry_run": True, "position_sec": int(pos0),
                        "note": "duration unknown - a live run would probe the TV overlay first"}
            dur = _probe_duration_overlay(pos0)
            dur_src = "overlay"
            if dur is None:
                return {"ok": False,
                        "error": "Length unknown - could not read the time from the TV overlay"}
        target = frac * dur
    elif body.position_sec is not None:
        target = float(body.position_sec)
    else:
        return {"ok": False, "error": "send 'fraction' (0-1) or 'position_sec'"}

    if dur:
        target = min(max(0.0, target), max(0.0, dur - 10))
    else:
        target = max(0.0, target)

    step = _SEEK_STEPS.get(app) or _SEEK_STEP_DEFAULT
    total = 0
    landed = pos0
    no_move = 0

    for it in range(6):
        p = _read_progress()
        if not p.get("ok"):
            return {"ok": False, "error": "playback session vanished mid-seek",
                    "position_sec": int(landed), "presses": total}
        t_read = time.time()
        pos = float(p.get("position_sec") or 0)
        landed = pos
        playing = bool(p.get("playing"))
        delta = target - (pos + (1.2 if playing else 0.0))  # adb latency lead
        if abs(delta) <= max(_SEEK_TOL, step * 0.5):
            _PROG_CACHE.update(at=0.0, data=None)  # next poll re-reads
            return {"ok": True, "dry_run": body.dry_run, "target_sec": round(target),
                    "landed_sec": int(pos), "delta_sec": round(target - pos, 1),
                    "presses": total, "iterations": it, "step_sec": step,
                    "duration_sec": dur, "duration_source": dur_src}
        n = int(round(abs(delta) / step)) or 1
        n = min(n, _SEEK_MAX_BURST, _SEEK_MAX_TOTAL - total)
        if n <= 0:
            break
        if body.dry_run:
            return {"ok": True, "dry_run": True, "target_sec": round(target),
                    "position_sec": int(pos), "planned_presses": n,
                    "direction": "forward" if delta > 0 else "back",
                    "step_sec": step, "duration_sec": dur,
                    "duration_source": dur_src}
        if not _send_keys(KEY_RIGHT if delta > 0 else KEY_LEFT, n):
            return {"ok": False, "error": "adb could not send the key events",
                    "position_sec": int(pos), "presses": total}
        total += n
        time.sleep(0.9 if it == 0 else 0.7)
        p2 = _read_progress()
        t2 = time.time()
        if not p2.get("ok"):
            break
        pos2 = float(p2.get("position_sec") or 0)
        seek_move = (pos2 - pos) - (max(0.0, t2 - t_read) if playing else 0.0)
        if n >= 6 and abs(seek_move) > 0.4 * n:  # learn the real step
            step = min(120.0, max(1.0, round(abs(seek_move) / n, 1)))
            _SEEK_STEPS[app] = step
        if abs(seek_move) < 1.0:
            no_move += 1
            if no_move >= 2:
                return {"ok": False, "reason": "no_movement",
                        "error": "Seek keys had no effect - is SmartTube in seek-confirm mode?",
                        "position_sec": int(pos2), "presses": total}
        else:
            no_move = 0
        landed = pos2
        if n <= 2 and abs(target - pos2) > abs(delta):  # nudge overshot - stop
            break

    final = _read_progress()
    if final.get("ok"):
        landed = float(final.get("position_sec") or landed)
    _PROG_CACHE.update(at=0.0, data=None)
    return {"ok": True, "target_sec": round(target), "landed_sec": int(landed),
            "delta_sec": round(target - landed, 1), "presses": total,
            "step_sec": step, "duration_sec": dur, "duration_source": dur_src,
            "approx": abs(target - landed) > max(_SEEK_TOL * 2, step)}


@router.post("/seek")
async def seek(body: SeekBody) -> dict:
    return await asyncio.to_thread(_do_seek, body)


# --- volume (set the level directly instead of button mashing) ------------
# Fire TV volume: no absolute-set path on this build (no `media` binary;
# `cmd media_session volume` prints nothing). A VOLUME keyevent moves N
# units on the 0-100 speaker scale (Max live-verified via dumpsys audio).
# One probe press measures N, then bursts + verify land exactly or within
# one step of the target.

VOL_UP = 24    # KEYCODE_VOLUME_UP
VOL_DOWN = 25  # KEYCODE_VOLUME_DOWN
VOL_MAX = 100  # speaker scale, live-verified (dumpsys audio: Max: 100)

_VOL_LOCK = threading.Lock()
_VOL_STATE: dict = {"step": None}  # measured units per keyevent


class VolumeBody(BaseModel):
    level: int | None = None  # absolute target 0-100
    delta: int | None = None  # relative change
    dry_run: bool = False


def _read_volume() -> dict:
    """Current speaker volume - one cheap adb call (`settings get`)."""
    out = _adb_shell("settings get system volume_music_speaker", timeout=10)
    m = re.search(r"\d+", out or "")
    if not m:
        return {"ok": False, "error": "could not read the TV volume"}
    return {"ok": True, "level": int(m.group(0)), "max": VOL_MAX}


def _do_volume(body: VolumeBody) -> dict:
    """Blocking worker (thread): probe-measure, burst, verify, correct."""
    if not _VOL_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "A volume change is already running"}
    try:
        cur = _read_volume()
        if not cur.get("ok"):
            return cur
        if body.delta is not None:
            target = cur["level"] + int(body.delta)
        elif body.level is not None:
            target = int(body.level)
        else:
            return {"ok": False, "error": "send 'level' (0-100) or 'delta'"}
        target = max(0, min(VOL_MAX, target))

        if body.dry_run:
            return {"ok": True, "dry_run": True, "level": cur["level"],
                    "target": target, "planned_presses": abs(target - cur["level"])}

        level = cur["level"]
        presses = 0
        step = _VOL_STATE["step"]
        probe_fails = 0
        for _ in range(5):
            d = target - level
            if d == 0 or (step and abs(d) <= step * 0.5):
                break
            key = VOL_UP if d > 0 else VOL_DOWN
            if step is None:
                n = 1  # probe press: measure the real units per keyevent
            else:
                n = min(int(round(abs(d) / step)) or 1, 120)
            if not _send_keys(key, n):
                return {"ok": False, "error": "adb could not send the volume key",
                        "level": level, "presses": presses}
            presses += n
            time.sleep(0.5)
            r = _read_volume()
            if not r.get("ok"):
                break
            moved = r["level"] - level
            level = r["level"]
            if step is None:
                if abs(moved) >= 1:
                    step = min(50, abs(moved))
                    _VOL_STATE["step"] = step
                else:
                    probe_fails += 1
                    if probe_fails >= 2:
                        return {"ok": False, "level": level, "presses": presses,
                                "error": "The TV volume did not react to the key"}
        return {"ok": True, "level": level, "target": target, "delta": level - target,
                "presses": presses, "step": _VOL_STATE["step"]}
    finally:
        _VOL_LOCK.release()


@router.get("/volume")
async def volume_get() -> dict:
    return await asyncio.to_thread(_read_volume)


@router.post("/volume")
async def volume_set(body: VolumeBody) -> dict:
    return await asyncio.to_thread(_do_volume, body)


# --- power ---------------------------------------------------------------
# OFF = graceful standby through the HA androidtv integration - the exact
# call the HA card's power button makes (`input keyevent 224 && input
# keyevent 223`). ON = MENU then HOME ADB keyevents, the wake sequence
# verified on this TV (plain POWER/WAKEUP keyevents do NOT wake it). The
# hard-cut plug stays a manual emergency lever - /power never touches it.


class PowerBody(BaseModel):
    action: str = "toggle"
    dry_run: bool = False


def _power_direction(state: str) -> str:
    """Which way a toggle should go, from the HA media_player state."""
    return "on" if state in ("off", "standby", "unavailable", "unknown", "") else "off"


def _tcp_open(timeout: float = 2.5) -> bool:
    """TCP probe of the TV's ADB port - ground truth for reachability."""
    host, _, port = ADB_HOST.partition(":")
    try:
        with socket.create_connection((host, int(port or 5555)), timeout=timeout):
            return True
    except OSError:
        return False


def _wakefulness() -> str:
    out = _adb_shell("dumpsys power | grep mWakefulness=", timeout=6)
    m = re.search(r"mWakefulness=(\w+)", out or "")
    return m.group(1) if m else ""


def _adb_direct(args: list[str], timeout: int = 12) -> bool:
    """One adb command straight at the TV, re-connecting once if needed."""
    for attempt in (1, 2):
        try:
            proc = subprocess.run(
                [ADB_BIN, "-s", ADB_HOST, *args], capture_output=True, text=True, timeout=timeout
            )
            if proc.returncode == 0 and "error" not in (proc.stdout or "").lower():
                return True
        except Exception:  # noqa: BLE001
            pass
        if attempt == 1:
            try:
                subprocess.run([ADB_BIN, "connect", ADB_HOST], capture_output=True, text=True, timeout=8)
            except Exception:  # noqa: BLE001
                pass
    return False


async def _wake_tv() -> dict:
    """Wake a sleeping TV: connect if needed, then MENU + HOME."""
    if not _tcp_open():
        try:
            subprocess.run([ADB_BIN, "connect", ADB_HOST], capture_output=True, text=True, timeout=8)
        except Exception:  # noqa: BLE001
            pass
    if not _tcp_open():
        return {"woke": False, "error": "TV unreachable over Wi-Fi - press the physical remote"}
    if _wakefulness() == "Awake":
        return {"woke": True, "already": True, "via": "probe"}
    _adb_direct(["shell", "input", "keyevent", "82"])
    await asyncio.sleep(0.9)
    _adb_direct(["shell", "input", "keyevent", "3"])
    await asyncio.sleep(1.5)
    for _ in range(5):
        if _tcp_open() and _wakefulness() == "Awake":
            return {"woke": True, "via": "keyevents"}
        await asyncio.sleep(1.4)
    return {"woke": False, "error": "TV did not wake from ADB - press the physical remote"}


async def _launch_app(pkg: str, label: str) -> dict:
    """Open an app on the TV (monkey); wake the TV first if it is asleep."""
    if _wakefulness() != "Awake":
        res = await _wake_tv()
        if not res.get("woke"):
            return {"ok": False, "error": res.get("error", "TV unreachable - cannot launch")}
    if not _adb_direct(
        ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"], timeout=15
    ):
        return {"ok": False, "error": "launch failed - is the TV awake?"}
    return {"ok": True, "detail": f"Opening {label}"}


@router.post("/power")
async def power(body: PowerBody) -> dict:
    action = (body.action or "toggle").lower()
    status, data = _ha(f"/api/states/{FIRETV_ENTITY}", timeout=8)
    state = data.get("state", "") if status == 200 and isinstance(data, dict) else ""
    if action == "toggle":
        action = _power_direction(state)
    if action not in ("on", "off"):
        return {"ok": False, "error": "action must be toggle|on|off"}

    if body.dry_run:
        return {"ok": True, "dry_run": True, "action": action, "state": state}

    if action == "on":
        res = await _wake_tv()
        if res.get("woke"):
            detail = "TV already on" if res.get("already") else "TV on"
            return {"ok": True, "action": "on", "woke": True, "detail": detail}
        return {"ok": False, "action": "on", "error": res.get("error", "wake failed")}

    # off: graceful standby, parity with the HA card's power button
    res = _media_service("turn_off")
    via = "ha"
    if not res.get("ok") and _adb_direct(["shell", "input", "keyevent", "223"]):
        via = "adb"
        res = {"ok": True}
    if not res.get("ok"):
        return {"ok": False, "action": "off", "error": "turn_off failed - TV unreachable?"}
    for _ in range(4):
        await asyncio.sleep(1.3)
        if not _tcp_open() or _wakefulness() in ("Asleep", "Dozing"):
            return {"ok": True, "action": "off", "slept": True, "detail": "TV off", "via": via}
    return {"ok": True, "action": "off", "slept": False, "detail": "Sleep sent", "via": via}


# --- cast: push a video from the PC to the TV ------------------------------
# The plugin replacement for the old Ctrl+Shift+A AutoHotkey flow. The PC
# side needs no extension and no hotkey: Zen/Chromium publish the playing
# tab URL over MPRIS, the omarchy-media-bridge (port 5078 on the PC)
# exposes it, and POST /cast-now grabs + casts it. firetv.py does the real
# work (wake TV, deep link into SmartTube/Stremio, verify playing), so each
# real cast runs as a background job and callers poll /cast-status.

FIRETV_SCRIPT = os.environ.get("FIRETV_SCRIPT", "/home/nikhil/.hermes/scripts/firetv.py")
PC_BRIDGE_URL = os.environ.get("PC_BRIDGE_URL", "http://100.127.154.118:5078/media")

YT_VIDEO_ID = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})")
YT_START_T = re.compile(r"[?&]t=(\d+)")
STREMIO_ROUTE = re.compile(r"detail/(movie|series|other|tv)/([^/?#\s]+)(?:/([^/?#\s]+))?")

_CAST_JOBS: dict[str, dict] = {}
_CAST_SEQ = [0]


def _save_now_playing(vid: str | None, watch_url: str, extras: dict | None = None) -> None:
    """Mirror firetv-cast's record so /progress resolves the duration by ID."""
    try:
        rec = {"video_id": vid, "watch_url": watch_url, "casted_at": time.time()}
        if extras:
            rec.update(extras)
        p = Path(CAST_STATE)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec))
    except Exception:  # noqa: BLE001 - the record is an optimization, never fatal
        pass


def _classify_url(url: str) -> dict:
    """YouTube watch URL or Stremio detail URL -> deep-link payload; else kind None."""
    url = (url or "").strip()
    vid = YT_VIDEO_ID.search(url)
    if vid:
        m = YT_START_T.search(url)
        return {
            "kind": "youtube",
            "video_id": vid.group(1),
            "watch_url": f"https://www.youtube.com/watch?v={vid.group(1)}"
            + (f"&t={m.group(1)}" if m else ""),
        }
    m = STREMIO_ROUTE.search(url)
    if m:
        type_, meta_id, raw_vid = m.group(1), m.group(2), m.group(3)
        if type_ in ("movie", "series"):
            vid_s = unquote(raw_vid) if raw_vid else None
            link = f"stremio:///detail/{type_}/{meta_id}"
            if vid_s:
                link += "/" + quote(vid_s, safe="")
            return {
                "kind": "stremio",
                "meta_type": type_,
                "meta_id": meta_id,
                "video": vid_s,
                "deep_link": link + "?autoPlay=true",
            }
    return {"kind": None, "url": url[:200]}


def _grab_pc_media(timeout: float = 4.0) -> dict:
    """Current playing media on the PC, via the omarchy media bridge."""
    try:
        with urllib.request.urlopen(PC_BRIDGE_URL, timeout=timeout) as resp:
            data = json.loads(resp.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001 - surface to UI, never crash the route
        return {"ok": False, "error": f"PC bridge unreachable: {exc}"[:140]}
    if not isinstance(data, dict) or not data.get("ok"):
        return {
            "ok": False,
            "error": "nothing playing on the PC"
            if isinstance(data, dict) else "PC bridge returned junk",
        }
    return data


def _run_firetv(mode: str, link: str) -> tuple[bool, str]:
    """firetv.py deep-link call. Returns (playing, tail_of_output)."""
    try:
        proc = subprocess.run(
            ["python3", FIRETV_SCRIPT, mode, link],
            capture_output=True, text=True, timeout=240,
        )
    except subprocess.TimeoutExpired:
        return False, "firetv script timeout"
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if mode == "link-smarttube":
        ok = "RESULT: PLAYING" in out
    else:  # link-stremio: firetv.py exits 0 on success, rc is the fallback signal
        ok = "RESULT: PLAYING" in out or proc.returncode == 0
    return ok, out[-2000:]


def _start_cast(cls: dict, dry_run: bool) -> dict:
    """Launch the cast job (or just report the link on dry_run)."""
    link = cls["watch_url"] if cls["kind"] == "youtube" else cls["deep_link"]
    if dry_run:
        return {"ok": True, "dry_run": True, "kind": cls["kind"], "deep_link": link}
    _CAST_SEQ[0] += 1
    job = f"cast-{int(time.time())}-{_CAST_SEQ[0]}"
    _CAST_JOBS[job] = {"state": "running", "kind": cls["kind"], "started": time.time()}

    async def _job() -> None:
        if cls["kind"] == "youtube":
            ok, out = await asyncio.to_thread(_run_firetv, "link-smarttube", cls["watch_url"])
            if ok:
                _save_now_playing(cls["video_id"], cls["watch_url"])
        else:
            ok, out = await asyncio.to_thread(_run_firetv, "link-stremio", cls["deep_link"])
            if ok:
                _save_now_playing(None, cls["deep_link"], extras={
                    "kind": "stremio",
                    "meta_type": cls["meta_type"],
                    "meta_id": cls["meta_id"],
                    "video": cls.get("video"),
                })
        rec = _CAST_JOBS.get(job)
        if rec:
            rec.update(
                state="ok" if ok else "fail",
                finished=time.time(),
                link=link,
                error=None if ok else (out[-400:] or "firetv script reported failure"),
            )

    asyncio.create_task(_job())
    return {"ok": True, "job": job, "kind": cls["kind"], "deep_link": link}


class CastBody(BaseModel):
    url: str
    dry_run: bool = False


class CastNowBody(BaseModel):
    dry_run: bool = False


@router.post("/cast")
async def cast(body: CastBody) -> dict:
    cls = _classify_url(body.url)
    if not cls["kind"]:
        return {
            "ok": False,
            "error": "no youtube video id or stremio detail url",
            "url": (body.url or "")[:200],
        }
    return _start_cast(cls, body.dry_run)


@router.get("/grab")
async def grab() -> dict:
    data = _grab_pc_media()
    if data.get("ok"):
        cls = _classify_url(data.get("url", ""))
        data["castable"] = bool(cls["kind"])
        data["kind"] = cls["kind"]
    return data


@router.post("/cast-now")
async def cast_now(body: CastNowBody) -> dict:
    data = _grab_pc_media()
    if not data.get("ok"):
        return {"ok": False, "error": data.get("error", "nothing playing on the PC")}
    cls = _classify_url(data.get("url", ""))
    if not cls["kind"]:
        return {
            "ok": False,
            "error": "PC media is not a castable YouTube/Stremio URL",
            "url": (data.get("url") or "")[:200],
            "title": data.get("title"),
        }
    res = _start_cast(cls, body.dry_run)
    res["grabbed"] = {
        "title": data.get("title"),
        "channel": data.get("channel"),
        "player": data.get("player"),
        "status": data.get("status"),
    }
    return res


@router.get("/cast-status")
async def cast_status(job: str = "") -> dict:
    if not job:
        return {"ok": False, "error": "job required"}
    rec = _CAST_JOBS.get(job)
    if not rec:
        return {"ok": False, "error": "unknown job"}
    out = dict(rec)
    out["ok"] = True  # route-level success; the job's own state travels in `state`
    return out
