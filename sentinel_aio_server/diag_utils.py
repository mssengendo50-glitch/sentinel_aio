"""
Helpers that turn a raw diagnostic payload into something displayable.

Everything here is *dynamic*: any key the firmware adds later is shown
automatically (with a prettified name). The FIELD_META table only adds
nicer labels / units / scaling for keys we already know about.
"""
import re
from datetime import timedelta

# ---------------------------------------------------------------------------
# Field metadata
# key -> (label, unit, scale)   scale: divide raw value by this (None = as-is)
# Keys can be a leaf name ("vbat") or a full dotted path ("STM.illum.exp_us").
# Full paths win over leaf names.
# ---------------------------------------------------------------------------
FIELD_META = {
    # MSPM0 battery / charger
    "soc": ("State of charge", "%", None),
    "soh": ("State of health", "%", None),
    "vbat": ("Battery voltage", "V", 1000),
    "ibat": ("Battery current", "mA", None),
    "vchg": ("Charger input voltage", "V", 1000),
    "vsys": ("System voltage", "V", 1000),
    "ichg": ("Charge current", "mA", None),
    "avgi": ("Average current", "mA", None),
    "avgpwr": ("Average power", "mW", None),
    "gtmp": ("Gauge temperature", "°C", None),
    "ctmp": ("Charger temperature", "°C", None),
    "btmp": ("Battery temperature", "°C", 10),
    "cycles": ("Charge cycles", "", None),
    "adapter": ("Adapter connected", "", None),
    "state": ("Charger state", "", None),
    "safety": ("Gauge SafetyStatus", "", None),
    "battstat": ("Gauge BatteryStatus", "", None),
    "chgflags": ("Charger flags", "", None),
    "faultflags": ("Charger fault flags", "", None),
    "chgstat": ("Charge status", "", None),
    "lowbattery": ("Low battery shutdown", "", None),
    "wake_interval": ("Wake interval", "min", None),
    "wake_mode": ("Wake mode", "", None),
    "trigger": ("Wake trigger", "", None),
    "vreg": ("Charge voltage limit", "V", 1000),
    "cfg_ichg": ("Charge current limit", "mA", None),
    "iindpm": ("Input current limit", "mA", None),
    "vindpm": ("Input voltage limit", "V", 1000),
    "vsysmin": ("Min system voltage", "V", 1000),
    "iprechg": ("Pre-charge current", "mA", None),
    "iterm": ("Termination current", "mA", None),
    "lux": ("Ambient light", "lux", None),
    "accel_x": ("Accel X", "mg", None),
    "accel_y": ("Accel Y", "mg", None),
    "accel_z": ("Accel Z", "mg", None),
    # last_session
    "ended": ("Ended by", "", None),
    "seconds_on": ("Time on", "s", None),
    "unanswered_pulses": ("Unanswered pulses", "", None),
    "fault_source": ("Fault source", "", None),
    # last_lora_tx
    "MSPM0.last_lora_tx.status": ("Status", "", None),
    "image_id": ("Image ID", "", None),
    "diagnostics": ("Diagnostics sent", "", None),
    "image": ("Image sent", "", None),
    "frames_sent": ("Frames sent", "", None),
    "frames_refused": ("Frames refused", "", None),
    "frames_no_tx_done": ("Frames without TX-done", "", None),
    "seconds": ("Duration", "s", None),
    "sessions": ("Sessions", "", None),
    "sessions_short": ("Short sessions", "", None),
    # exposure seed / illumination / capture
    "valid": ("Valid", "", None),
    "exp_us": ("Exposure", "ms", 1000),
    "gain_mdB": ("Gain", "dB", 1000),
    "awb_K": ("White balance", "K", None),
    "lux_milli": ("Light level", "lux", 1000),
    "als_ch0": ("ALS channel 0", "", None),
    "als_ch1": ("ALS channel 1", "", None),
    "als_gain": ("ALS gain", "", None),
    "on_lux_milli": ("LED on below", "lux", 1000),
    "off_lux_milli": ("LED off above", "lux", 1000),
    "led_voltage_mv": ("LED voltage", "V", 1000),
    "seeded": ("Seeded", "", None),
    "seed_len": ("Seed length", "", None),
    "frames": ("Frames", "", None),
    "pir_to_capture_ms": ("PIR → capture", "ms", None),
    "on": ("On", "", None),
    "current_ma": ("Current", "mA", None),
    # wake counters
    "MSPM0.wake.trigger": ("Last trigger", "", None),
    "total": ("Total wakes", "", None),
    "pir": ("PIR wakes", "", None),
    "pir_blocked": ("PIR blocked", "", None),
    "inactivity_timeouts": ("Inactivity timeouts", "", None),
    # STM
    "lte_stat": ("LTE status", "", None),
    "lte_sig": ("Signal (CSQ)", "", None),
    "net": ("Network", "", None),
    "lte_Model": ("Modem", "", None),
    "sim_pres": ("SIM present", "", None),
    "sim_num": ("SIM ICCID", "", None),
    "total_pipe_runs": ("AI pipeline runs", "", None),
    "sd_pres": ("SD card present", "", None),
    "sd_used": ("SD used", "MB", None),
    "SDPercentage": ("SD used", "%", None),
    "Sd-MediaOpenTime": ("SD open time", "ms", None),
    "InferenceTimeMs": ("Inference time", "ms", None),
    "cam_res": ("Camera resolution", "", None),
    "cropped": ("Cropped", "", None),
    "unSentCount": ("Unsent items", "", None),
    "boundingBoxeCount": ("Detections", "", None),
    "boundingBoxes": ("Bounding boxes", "", None),
    "Device AP-Name": ("Device AP name", "", None),
    "Device AP-password": ("Device AP password", "", None),
    "Wifi SSID": ("Wi-Fi SSID", "", None),
    "Wifi Password": ("Wi-Fi password", "", None),
    "fw": ("Firmware", "", None),
    "fw_git": ("Firmware git", "", None),
    "fw_build": ("Firmware build", "", None),
    "board": ("Board revision", "", None),
    "uptime_s": ("Uptime", "s", None),
    "connectivity": ("Uplink", "", None),
    "reset_cause": ("Reset cause", "", None),
    "active": ("Active slot", "", None),
    "trial": ("Trial", "", None),
    "trial_count": ("Trial count", "", None),
    "last_update": ("Last update", "", None),
    "slot": ("Slot", "", None),
    "STM.model.status": ("Status", "", None),
    "build_id": ("Build ID", "", None),
    "note": ("Note", "", None),
}

SECTION_TITLES = {
    "MSPM0": "Power & wake controller (MSPM0)",
    "STM": "Main processor (STM32)",
    "last_session": "Last session",
    "last_lora_tx": "Last LoRa transmission",
    "seed": "Camera exposure seed",
    "led": "Illumination LED",
    "wake": "Wake counters",
    "fw_slot": "Firmware slot",
    "model": "AI model",
    "illum": "Illumination config",
    "capture": "Last capture",
}

# Flat keys inside a section are grouped into these sub-cards (in order).
# Keys not listed land in "Other" - so new firmware fields still show up.
FLAT_GROUPS = {
    "MSPM0": [
        ("Battery", ["soc", "soh", "vbat", "ibat", "avgi", "avgpwr", "cycles", "btmp", "gtmp", "lowbattery"]),
        ("Charger", ["adapter", "vchg", "vsys", "ichg", "ctmp", "state", "chgstat"]),
        ("Status flags", ["safety", "battstat", "chgflags", "faultflags"]),
        ("Wake & sensors", ["trigger", "wake_interval", "wake_mode", "lux", "accel_x", "accel_y", "accel_z"]),
        ("Charger config", ["vreg", "cfg_ichg", "iindpm", "vindpm", "vsysmin", "iprechg", "iterm"]),
    ],
    "STM": [
        ("System", ["fw", "fw_build", "fw_git", "board", "uptime_s", "reset_cause"]),
        ("Connectivity", ["connectivity", "lte_stat", "lte_sig", "net", "lte_Model", "sim_pres", "sim_num",
                          "Wifi SSID", "Wifi Password", "Device AP-Name", "Device AP-password"]),
        ("Storage", ["sd_pres", "sd_used", "SDPercentage", "Sd-MediaOpenTime", "unSentCount"]),
        ("Camera & AI", ["cam_res", "cropped", "InferenceTimeMs", "total_pipe_runs", "boundingBoxeCount"]),
    ],
}

SECRET_PATTERN = re.compile(r"pass|pwd|secret|token|apikey|api_key", re.I)


def is_secret(key):
    return bool(SECRET_PATTERN.search(key))


def prettify_key(key):
    s = re.sub(r"[_\-]+", " ", key)
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    return s.strip().capitalize()


def meta_for(path, key):
    return FIELD_META.get(path) or FIELD_META.get(key) or (prettify_key(key), "", None)


def csq_to_dbm(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    if 0 <= v <= 31:
        return -113 + 2 * v
    return None


def scaled_value(path, key, value):
    """Numeric value after unit scaling (for charts). None if not numeric."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    _, _, scale = meta_for(path, key)
    if scale:
        return round(value / scale, 4)
    return value


def format_value(path, key, value):
    """Return (display_text, unit) for a scalar."""
    label, unit, scale = meta_for(path, key)
    if value is None or value == "":
        return "—", ""
    if isinstance(value, bool):
        return ("Yes" if value else "No"), ""
    if isinstance(value, (int, float)):
        if key == "lte_sig":
            dbm = csq_to_dbm(value)
            return (f"{value} ({dbm} dBm)" if dbm is not None else str(value)), ""
        if scale:
            v = value / scale
            text = f"{v:.3f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))
            return text, unit
        if key == "uptime_s" and value >= 3600:
            return str(timedelta(seconds=int(value))), ""
        return str(value), unit
    return str(value), unit


# ---------------------------------------------------------------------------
# Row status hints (colour coding in the UI)
# ---------------------------------------------------------------------------
def row_status(path, key, value):
    try:
        if key in ("safety", "faultflags") and isinstance(value, str) and value.lower().startswith("0x"):
            return "bad" if int(value, 16) else "ok"
        if key == "lowbattery":
            return "bad" if value else "ok"
        if key == "reset_cause" and isinstance(value, str):
            v = value.lower()
            if "brown" in v or "watchdog" in v or "wdg" in v or "fault" in v:
                return "warn"
        if key in ("frames_refused", "frames_no_tx_done", "unanswered_pulses", "sessions_short") and isinstance(value, (int, float)):
            return "warn" if value > 0 else "ok"
        if key == "fault_source" and isinstance(value, (int, float)):
            return "warn" if value else "ok"
        if path == "STM.model.status" and isinstance(value, str):
            return "ok" if value.lower() == "ok" else "warn"
        if path == "MSPM0.last_lora_tx.status" and isinstance(value, str):
            return "ok" if value.lower() in ("done", "ok") else "warn"
        if key == "SDPercentage" and isinstance(value, (int, float)):
            return "bad" if value >= 90 else ("warn" if value >= 75 else "ok")
        if key == "soc" and isinstance(value, (int, float)):
            return "bad" if value <= 10 else ("warn" if value <= 20 else "ok")
        if key == "trial" and value is True:
            return "warn"
        if key == "sd_pres" and not value:
            return "bad"
    except (TypeError, ValueError):
        pass
    return ""


# ---------------------------------------------------------------------------
# Payload -> sections for the template
# ---------------------------------------------------------------------------
def _row(path, key, value):
    text, unit = format_value(path, key, value)
    label, _, _ = meta_for(path, key)
    return {
        "key": key,
        "path": path,
        "label": label,
        "value": text,
        "unit": unit,
        "raw": value,
        "status": row_status(path, key, value),
        "secret": is_secret(key) and value not in (None, ""),
    }


def _group(title, path_prefix, data):
    """A titled card of scalar rows + optional table for list values."""
    rows, tables = [], []
    for key, value in data.items():
        path = f"{path_prefix}.{key}" if path_prefix else key
        if isinstance(value, list):
            tables.append(_table(path, key, value))
        elif not isinstance(value, dict):
            rows.append(_row(path, key, value))
    return {"title": title, "rows": rows, "tables": tables}


def _table(path, key, items):
    label, _, _ = meta_for(path, key)
    if items and all(isinstance(i, dict) for i in items):
        cols = []
        for i in items:
            for k in i:
                if k not in cols:
                    cols.append(k)
        return {"title": label, "columns": cols,
                "rows": [[i.get(c, "") for c in cols] for i in items], "empty": False}
    return {"title": label, "columns": ["value"], "rows": [[i] for i in items], "empty": not items}


def build_sections(payload):
    """
    Returns a list of sections:
      {"title", "key", "groups": [{"title", "rows", "tables"}]}
    Nested dicts become their own groups; flat keys are grouped via FLAT_GROUPS.
    """
    if not isinstance(payload, dict):
        return []
    sections = []
    envelope = {k: v for k, v in payload.items() if not isinstance(v, dict)}

    for sec_key, sec_val in payload.items():
        if not isinstance(sec_val, dict):
            continue
        groups = []
        flat = {k: v for k, v in sec_val.items() if not isinstance(v, dict)}
        used = set()
        for title, keys in FLAT_GROUPS.get(sec_key, []):
            sub = {k: flat[k] for k in keys if k in flat}
            used.update(sub)
            if sub:
                groups.append(_group(title, sec_key, sub))
        rest = {k: v for k, v in flat.items() if k not in used}
        if rest:
            groups.append(_group("Other" if groups else "Values", sec_key, rest))
        for k, v in sec_val.items():
            if isinstance(v, dict):
                groups.append(_nested_group(f"{sec_key}.{k}", k, v))
        sections.append({
            "key": sec_key,
            "title": SECTION_TITLES.get(sec_key, prettify_key(sec_key) if sec_key.islower() else sec_key),
            "groups": groups,
        })

    if envelope:
        sections.append({"key": "_envelope", "title": "Envelope",
                         "groups": [_group("Packet", "", envelope)]})
    return sections


def _nested_group(path, key, data):
    g = _group(SECTION_TITLES.get(key, prettify_key(key)), path, data)
    # deeper nesting: flatten with dotted labels
    for k, v in data.items():
        if isinstance(v, dict):
            for kk, vv in _flatten(v, f"{path}.{k}"):
                r = _row(kk, kk.rsplit(".", 1)[-1], vv)
                r["label"] = f"{prettify_key(k)} · {r['label']}"
                g["rows"].append(r)
    return g


def _flatten(obj, prefix=""):
    for k, v in obj.items():
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            yield from _flatten(v, p)
        else:
            yield p, v


def flatten_payload(payload):
    """dotted.path -> raw value, for CSV exports. Lists are JSON-encoded."""
    import json
    out = {}
    if isinstance(payload, dict):
        for p, v in _flatten(payload):
            out[p] = json.dumps(v) if isinstance(v, (list, dict)) else v
    return out


def numeric_series_point(payload):
    """dotted.path -> scaled numeric value (for the dynamic chart)."""
    out = {}
    if isinstance(payload, dict):
        for p, v in _flatten(payload):
            key = p.rsplit(".", 1)[-1]
            if key == "lte_sig":
                dbm = csq_to_dbm(v)
                if dbm is not None:
                    out[p] = dbm
                continue
            sv = scaled_value(p, key, v)
            if sv is not None:
                out[p] = sv
    return out


def metric_label(path):
    key = path.rsplit(".", 1)[-1]
    label, unit, _ = meta_for(path, key)
    if key == "lte_sig":
        label, unit = "Signal", "dBm"
    parts = path.split(".")
    ctx = ""
    if len(parts) > 2:
        ctx = SECTION_TITLES.get(parts[-2], prettify_key(parts[-2])) + " · "
    root = parts[0] if len(parts) > 1 else ""
    return f"{root + ' · ' if root else ''}{ctx}{label}{f' ({unit})' if unit else ''}"


# ---------------------------------------------------------------------------
# Health checks -> list of {"level", "category", "message"}
# Only WARNING/ERROR are stored as ServerEvents; INFO is shown in the UI only.
# ---------------------------------------------------------------------------
def health_checks(payload, received_at=None, device_timestamp=None):
    issues = []
    if not isinstance(payload, dict):
        return issues
    m = payload.get("MSPM0") or {}
    s = payload.get("STM") or {}

    def add(level, cat, msg):
        issues.append({"level": level, "category": cat, "message": msg})

    # Power
    if m.get("lowbattery"):
        add("ERROR", "POWER", "Device reported critical low battery before sleep")
    soc = m.get("soc")
    if isinstance(soc, (int, float)) and soc <= 15 and not m.get("lowbattery"):
        add("WARNING", "POWER", f"Battery low: {soc}% state of charge")
    for key, name in (("safety", "Gauge safety"), ("faultflags", "Charger fault")):
        v = m.get(key)
        try:
            if isinstance(v, str) and int(v, 16):
                add("ERROR", "POWER", f"{name} flags set: {v}")
        except ValueError:
            pass
    ses = m.get("last_session") or {}
    if isinstance(ses.get("fault_source"), (int, float)) and ses.get("fault_source"):
        add("WARNING", "HEALTH", f"Last session fault source = {ses.get('fault_source')} (ended: {ses.get('ended', '?')})")
    if isinstance(ses.get("unanswered_pulses"), (int, float)) and ses.get("unanswered_pulses"):
        add("WARNING", "HEALTH", f"{ses['unanswered_pulses']} unanswered heartbeat pulse(s) in last session")

    # Radio
    lora = m.get("last_lora_tx") or {}
    if lora:
        st = str(lora.get("status", "")).lower()
        if st and st not in ("done", "ok", "idle"):
            add("WARNING", "RADIO", f"Last LoRa TX status: {lora.get('status')}")
        if (lora.get("frames_refused") or 0) > 0:
            add("WARNING", "RADIO", f"LoRa refused {lora['frames_refused']} of {lora.get('frames_sent', '?')} frames")
        if (lora.get("frames_no_tx_done") or 0) > 0:
            add("WARNING", "RADIO", f"{lora['frames_no_tx_done']} LoRa frame(s) never got TX-done")

    # System / firmware
    rc = s.get("reset_cause")
    if isinstance(rc, str) and any(x in rc.lower() for x in ("brown", "watchdog", "wdg", "fault", "hard")):
        add("WARNING", "HEALTH", f"STM32 reset cause: {rc}")
    model = s.get("model") or {}
    if model and str(model.get("status", "ok")).lower() != "ok":
        add("WARNING", "FIRMWARE", f"AI model status '{model.get('status')}' (slot {model.get('slot', '?')})")
    fws = s.get("fw_slot") or {}
    if fws.get("trial"):
        add("INFO", "FIRMWARE", f"Firmware running in trial mode on slot {fws.get('active', '?')} (attempt {fws.get('trial_count', '?')})")

    # Storage on device
    if s.get("sd_pres") in (0, False) and "sd_pres" in s:
        add("ERROR", "HEALTH", "SD card not detected")
    pct = s.get("SDPercentage")
    if isinstance(pct, (int, float)) and pct >= 90:
        add("WARNING", "STORAGE", f"Device SD card {pct}% full")
    if (s.get("unSentCount") or 0) > 0:
        add("INFO", "UPLOAD", f"{s['unSentCount']} item(s) still queued on the device")

    # Clock sanity
    if received_at and device_timestamp:
        drift = (device_timestamp - received_at).total_seconds()
        if drift > 300:
            add("WARNING", "CLOCK", f"Device clock is {int(drift // 60)} min ahead of the server")
        elif drift < -6 * 3600 and not (s.get("unSentCount") or 0):
            add("INFO", "CLOCK", f"Packet arrived {int(-drift // 3600)} h after its device timestamp (late upload or clock behind)")
    return issues
