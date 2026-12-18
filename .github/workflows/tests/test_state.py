from monitor import state


def test_missing_file_gives_defaults(tmp_path):
    st = state.load(str(tmp_path / "nope.json"))
    assert st["paused"] is False and st["interval_min"] == 120 and st["window_h"] == 24
    assert st["limits"]["pip"] == 100.0 and st["keys"] == [] and st["last_run"] is None


def test_corrupt_file_gives_defaults(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json")
    assert state.load(str(p))["interval_min"] == 120


def test_saved_values_survive_reload(tmp_path):
    p = str(tmp_path / "s.json")
    st = state.load(p)
    st["paused"] = True
    st["limits"]["pip"] = 50
    st["extra"] = 1
    state.save(st, p)
    st2 = state.load(p)
    assert st2["paused"] is True and st2["limits"]["pip"] == 50 and st2["limits"]["hz"] == 2.0
    assert st2["extra"] == 1
