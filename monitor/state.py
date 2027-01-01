"""Monitor settings + last-run memory, kept in one JSON file that the workflow carries between runs."""
import copy
import json
import os
import threading
from contextlib import contextmanager

from .analyze import DEFAULT_LIMITS

STATE_FILE = os.environ.get("MONITOR_STATE_FILE", "monitor_state.json")

LOCK = threading.RLock()

DEFAULTS = {
    "paused": False,
    "interval_min": 120,
    "window_h": 24,
    "email_on": True,          # send each report by email
    "telegram_on": False,      # send each report on Telegram (login codes and errors always go there)
    "charts_on": True,         # attach a 1-day ProductionLink chart of the wells that need a look
    "others_on": True,         # second email: the wells of the other companies
    "others_done": {},         # company id -> time it was last tried (the longest waiting goes first)
    "others_keys": {},         # company id -> items reported last time (for NEW markers)
    "others_result": "",       # how the second email went
    "limits": dict(DEFAULT_LIMITS),
    "last_run": None,          # ISO time (Cairo) of the last finished run
    "last_result": "",         # short text: ok / error message
    "keys": [],                # items reported last time (for NEW markers)
    "accounts": {},            # Telegram chat id -> ProductionLink email used by default
    "mail_key": "",            # mailbox link (encrypted) and its address
    "mail_user": "",
    "auto_code": False,        # take the login code from the linked mailbox
    "pl_wells": [],            # ProductionLink's list of wells in the last run
    "pl_prev": None,           # and in the run before that
    "sheet_recs": [],          # recommended changes to the SCADA sheet
    "sheet_seen": [],          # ids already announced
    "sheet_ignored": [],       # ids the user does not want to see again
    "sheet_answered": [],      # ids of questions about an email that were answered with a change
    "sheet_points": [],        # result of the all-column check
    "sheet_points_seen": [],   # ids of those that were already in a report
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
    with LOCK:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, indent=1, default=str)
        os.replace(tmp, path)


@contextmanager
def change():
    """Load, change, save in one go, so that a background step and a pressed button cannot undo each other."""
    with LOCK:
        st = load()
        yield st
        save(st)
