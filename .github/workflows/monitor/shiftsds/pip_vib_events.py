"""Table 4: PIP and vibration changes, either direction.
  Stop-type : PIP rises  >= 100 psi  while vibration (X or Y) falls >= 0.3 G
  Start-type: PIP drops  >= 100 psi  while vibration (X or Y) rises >= 0.3 G
Each change is measured as median of the 15 min after minus median of the 15 min before,
so single noisy readings don't count. Zero readings (sensor off / dropout) are removed first.
Changes inside a table-3 event are left out (already reported there)."""
import numpy as np, pandas as pd
PIP_MOVE = 100                     # psi
VIB_MOVE = 0.3                     # G
SIDE = pd.Timedelta(minutes=15)    # median window on each side of the change
ZERO = {'pip': 0.5, 'vib': 0.005}  # |value| below this = zero reading, ignored

def clean(t, v, zero):
    s = pd.Series(pd.to_numeric(pd.Series(np.asarray(v)), errors='coerce').values,
                  index=pd.DatetimeIndex(t)).dropna()
    s = s[~s.index.duplicated()].sort_index()
    return s[s.abs() >= zero]

def before_after(s):
    """Median of the SIDE before (excluding t) and of the SIDE after (including t), for every reading."""
    b = s.rolling(SIDE, closed='left').median()
    idx = s.index
    rev = pd.Series(s.values[::-1], index=pd.DatetimeIndex(idx.max() - idx + idx.min())[::-1])
    a = pd.Series(rev.rolling(SIDE, closed='right').median().values[::-1], index=idx)
    # require the "before" window to really cover data on both sides
    have_b = pd.Series(idx, index=idx).diff().fillna(pd.Timedelta(0)).cumsum() >= SIDE
    return b.where(have_b), a

def steps(s, move):
    """Times where the after-median minus before-median is >= move in size; one per change."""
    if len(s) < 10: return []
    b, a = before_after(s)
    d = (a - b).dropna()
    hit = d[d.abs() >= move]
    out, group = [], []
    for t, v in hit.items():
        if group and (t - group[-1][0] > SIDE or np.sign(v) != np.sign(group[-1][1])):
            out.append(max(group, key=lambda g: abs(g[1]))); group = []
        group.append((t, v))
    if group: out.append(max(group, key=lambda g: abs(g[1])))
    return [dict(t=t, d=v, before=b[t], after=a[t]) for t, v in out]

def changes(t, pip, vibx, viby, skip=()):
    """skip: list of (start, end) windows already reported in table 3."""
    p = clean(t, pip, ZERO['pip'])
    P = steps(p, PIP_MOVE)
    if not P: return []
    vib = []
    for ax, v in (('X', vibx), ('Y', viby)):
        if v is None: continue
        s = clean(t, v, ZERO['vib'])
        if len(s) < 10: continue
        b, a = before_after(s)
        vib.append((ax, s, b, a))
    res = []
    for e in P:
        if any(lo - SIDE <= e['t'] <= hi + SIDE for lo, hi in skip): continue
        best = None
        for ax, s, b, a in vib:
            w = (a - b)[e['t'] - SIDE:e['t'] + SIDE].dropna()          # vibration change near the PIP change
            if w.empty: continue
            want = -np.sign(e['d'])                                      # opposite direction to PIP
            cand = w[w * want >= VIB_MOVE]
            if cand.empty: continue
            tv = cand.abs().idxmax()
            if best is None or abs(cand[tv]) > abs(best[1]):
                best = (ax, cand[tv], b[tv], a[tv])
        if best:
            kind = 'Stop-type (PIP up, vib down)' if e['d'] > 0 else 'Start-type (PIP down, vib up)'
            res.append(dict(time=e['t'], kind=kind, pip=(e['before'], e['after']), ax=best[0], vib=(best[2], best[3])))
    return res
