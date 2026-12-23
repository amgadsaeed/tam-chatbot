"""Monitor settings + last-run memory, kept in one JSON file that the workflow carries between runs."""
import copy
import json
import os

from .analyze import DEFAULT_LIMITS

STATE_FILE = os.environ.get("MONITOR_STATE_FILE", "monitor_state.json")

DEFAULTS = {
    "paused": False,
    "interval_min": 120,
    "window_h": 24,
    "email_on": True,          # send each report by email
    "telegram_on": False,      # send each report on Telegram (login codes and errors always go there)
    "charts_on": True,         # attach a 1-day ProductionLink chart of the wells that need a look
    "limits": dict(DEFAULT_LIMITS),
    "last_run": None,          # ISO time (Cairo) of the last finished run
    "last_result": "",         # short text: ok / error message
    "keys": [],                # items reported last time (for NEW markers)
    "last_report_text": "",    # last Telegram summary, for the "Last report" button
}


def load(path=STATE_FILE):
    st = copy.deepcopy(DEFAULTS)
    try:
        with open(path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            old = saved.get("limits") or {}
            limits = {k: old.get(k, v) for k, v in st["limits"].items()}   # drops limits that no longer exist
            st.update(saved)
            st["limits"] = limits
    except (OSError, ValueError):
        pass
    return st


def save(st, path=STATE_FILE):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, default=str)
    os.replace(tmp, path)
