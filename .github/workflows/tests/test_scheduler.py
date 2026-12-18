"""Dry run of one monitor run with the browser part replaced by the sample zip."""
import asyncio
import os
import shutil
import types
from contextlib import asynccontextmanager
from datetime import datetime

import pytest

SAMPLE = os.environ.get("SAMPLE_ZIP", "")


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(("msg", text))
        bot = self

        class M:
            async def edit_text(self, t):
                bot.sent.append(("edit", t))
        return M()

    async def send_document(self, chat_id, f, filename=None):
        self.sent.append(("doc", filename))

    async def send_photo(self, chat_id, f, caption=None):
        self.sent.append(("photo", caption))


def fake_bot_module(tmp_path):
    @asynccontextmanager
    async def browser_page(debug_path):
        async with B.BROWSER_LOCK:
            yield None
    B = types.SimpleNamespace(LoginUI=lambda bot, chat: None, browser_page=browser_page,
                              BROWSER_LOCK=asyncio.Lock(), SessionEndedException=type("S", (Exception,), {}))
    return B


@pytest.fixture
def sched(tmp_path, monkeypatch):
    monkeypatch.setenv("MONITOR_STATE_FILE", str(tmp_path / "st.json"))
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.chdir(tmp_path)
    import importlib
    from monitor import state
    monkeypatch.setattr(state, "STATE_FILE", str(tmp_path / "st.json"))
    monkeypatch.setattr(state.load, "__defaults__", (str(tmp_path / "st.json"),))
    monkeypatch.setattr(state.save, "__defaults__", (str(tmp_path / "st.json"),))
    from monitor import scheduler
    monkeypatch.setattr(scheduler, "CHAT_ID", 1)
    scheduler.setup(fake_bot_module(tmp_path))
    return scheduler, state


@pytest.mark.skipif(not os.path.exists(SAMPLE), reason="set SAMPLE_ZIP")
def test_run_once_success(sched, monkeypatch, tmp_path):
    scheduler, state = sched

    async def fake_export(B, page, notify, login_ui, window_h, out_dir, now_fn):
        z = os.path.join(out_dir, "k.zip")
        shutil.copy(SAMPLE, z)
        from monitor.analyze import wells_in_zip
        return z, wells_in_zip(z) + ["NU-39"], "19/1665", []
    monkeypatch.setattr(scheduler, "export_company_zip", fake_export)
    monkeypatch.setattr(scheduler, "now", lambda: datetime(2026, 12, 18, 10, 27))
    bot = FakeBot()
    asyncio.run(scheduler.run_once(bot, "test"))
    texts = [t for k, t in bot.sent if k == "msg"]
    assert any("Khalda ESP monitor" in t and "NU-39" in t for t in texts)
    assert ("doc", "Khalda_ESP_report_20261218_1027.xlsx") in bot.sent
    st = state.load()
    assert st["last_result"].startswith("OK") and st["keys"] and st["last_run"] == "2026-12-18T10:27"


def test_run_once_failure_schedules_retry(sched, monkeypatch):
    scheduler, state = sched

    async def boom(*a, **k):
        raise RuntimeError("login page did not load")
    monkeypatch.setattr(scheduler, "export_company_zip", boom)
    monkeypatch.setattr(scheduler, "now", lambda: datetime(2026, 12, 18, 10, 0))
    monkeypatch.setattr(scheduler.asyncio, "sleep", lambda s: asyncio.sleep(0))
    bot = FakeBot()
    asyncio.run(scheduler.run_once(bot, "test"))
    st = state.load()
    assert st["last_result"].startswith("Failed")
    # next run due 20 minutes after the failure, not a full interval later
    assert st["last_run"] == "2026-12-18T08:20"
    assert any("try again in 20 minutes" in t for k, t in bot.sent if k == "msg")


def test_due_respects_pause_and_interval(sched, monkeypatch):
    scheduler, state = sched
    monkeypatch.setattr(scheduler, "now", lambda: datetime(2026, 12, 18, 12, 0))
    st = state.load()
    assert scheduler._due(st)                       # never ran
    st["last_run"] = "2026-12-18T11:00"
    assert not scheduler._due(st)                   # 60 min < 120 min
    st["last_run"] = "2026-12-18T10:00"
    assert scheduler._due(st)
    st["paused"] = True
    assert not scheduler._due(st)


def _run_with_error(sched, monkeypatch, msg):
    scheduler, state = sched
    calls = []

    async def boom(*a, **k):
        calls.append(1)
        raise Exception(msg)
    monkeypatch.setattr(scheduler, "export_company_zip", boom)
    monkeypatch.setattr(scheduler, "now", lambda: datetime(2026, 12, 18, 10, 0))
    bot = FakeBot()
    asyncio.run(scheduler.run_once(bot, "test"))
    return state.load(), calls, bot


def test_wrong_password_pauses_and_does_not_retry(sched, monkeypatch):
    st, calls, bot = _run_with_error(sched, monkeypatch, "Login failed: Unable to sign in")
    assert len(calls) == 1 and st["paused"] is True
    assert any("paused" in t.lower() for k, t in bot.sent if k == "msg")


def test_unanswered_code_waits_full_interval(sched, monkeypatch):
    st, calls, bot = _run_with_error(sched, monkeypatch, "Timed out waiting for your reply.")
    assert len(calls) == 1 and st["paused"] is False
    assert st["last_run"] == "2026-12-18T10:00"     # next run a full interval later


def test_running_flag_reset_when_telegram_fails(sched, monkeypatch):
    scheduler, state = sched

    class Broken(FakeBot):
        async def send_message(self, *a, **k):
            raise RuntimeError("network")
    asyncio.run(scheduler.run_once(Broken(), "test"))
    assert scheduler._running is False
