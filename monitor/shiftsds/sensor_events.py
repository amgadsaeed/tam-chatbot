"""Separate sheet: wells where PIP rises-drops-recovers, motor temp drops-rises-falls and
vibration (X or Y) falls-rises-falls, all together. No fixed thresholds; no SD reasons.
Usage: python3 -I sensor_events.py <zip|folder|file> <out.json>"""
import sys, json, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np, pandas as pd
from common import collect_files, read_table, find_col, well_name

W = pd.Timedelta(minutes=60)      # second move within 60 min before its peak/low, third move back within 60 min after
L = pd.Timedelta(hours=3)         # first move within 3 h before the second starts
TOG = pd.Timedelta(minutes=15)    # the three second-move peaks/lows within 15 min of each other
K = 6                             # every move >= K x the well's own normal noise
PIP_MIN = 20                      # main PIP move (low -> peak) must be > 20 psi
TMP_MIN = 5                       # main motor-temp move must be > 5 degF
VIB_MAX_LOW = 0.2                 # lowest of the four vibration values must be < 0.2 G (towards 0)

def big_enough(p, t, v):
    return (abs(p['v2'] - p['v1']) > PIP_MIN and abs(t['v2'] - t['v1']) > TMP_MIN
            and min(v['v0'], v['v1'], v['v2'], v['v3']) < VIB_MAX_LOW)

def noise(s):
    d = s.diff().abs().dropna()
    n = d.median() if len(d) else 0
    if not n > 0: n = d[d > 0].median() if (d > 0).any() else 0
    if not n > 0: n = (s.max() - s.min()) / 100
    return n if n > 0 else 1e-9

def patterns(t, v, shape):
    s = pd.Series(pd.to_numeric(pd.Series(np.asarray(v)), errors='coerce').values,
                  index=pd.DatetimeIndex(t)).dropna()
    s = s[~s.index.duplicated()].sort_index()
    if len(s) < 10: return []
    x = s if shape == 'peak' else -s            # every pattern in x is: fall, rise, fall
    thr = K * noise(x)
    xv, xi = x.values, x.index
    # candidates: top of the 60 min before AND the 60 min after (vectorised)
    rb = x.rolling(W).max().values
    tr = pd.DatetimeIndex(xi.max() - xi + xi.min())[::-1]           # reversed, increasing time
    rf = pd.Series(xv[::-1], index=tr).rolling(W).max().values[::-1]
    cand = np.where((xv >= rb) & (xv >= rf))[0]
    ev = []
    ns = xi.values.astype('datetime64[ns]').astype('int64')          # plain numbers: ~20x faster than time slices
    a0 = np.searchsorted(ns, ns[cand] - W.value, 'left')
    b1 = np.searchsorted(ns, ns[cand] + W.value, 'right')
    for j, i0, i1 in zip(cand, a0, b1):
        tp, xp = xi[j], xv[j]
        bmin, amin = xv[i0:j + 1].min(), xv[j:i1].min()
        up, back = xp - bmin, xp - amin
        if not (up >= thr and back >= thr and back >= 0.5 * up): continue
        lo, hi = x[tp - W:tp], x[tp:tp + W]
        tb = lo[lo <= bmin + 0.1 * up].index[-1]
        ta = hi[hi <= amin + 0.1 * back].index[0]
        pre = x[tb - L:tb]
        if pre.empty: continue
        fall = pre.max() - x[tb]
        if fall < thr: continue
        t0 = pre[pre >= x[tb] + 0.5 * fall].index[-1]          # half-way point of the first move
        lvl = s[t0 - pd.Timedelta(minutes=30):t0].median()     # level before the first move
        ev.append(dict(t0=t0, t1=tb, t2=tp, t3=ta, v0=lvl, v1=s[tb], v2=s[tp], v3=s[ta], size=up))
    out = []
    for e in sorted(ev, key=lambda e: -e['size']):
        if all(abs(e['t2'] - o['t2']) > W for o in out): out.append(e)
    return sorted(out, key=lambda e: e['t2'])

def combos(t, pip, tmot, vibx, viby):
    P, T = patterns(t, pip, 'dip'), patterns(t, tmot, 'peak')
    V = []
    for ax, v in (('X', vibx), ('Y', viby)):
        if v is not None: V += [dict(e, axis=ax) for e in patterns(t, v, 'peak')]
    res = []
    for p in P:
        tt = [e for e in T if abs(e['t2'] - p['t2']) <= TOG]
        vv = [e for e in V if abs(e['t2'] - p['t2']) <= TOG]
        if tt and vv:
            T1 = min(tt, key=lambda e: abs(e['t2'] - p['t2']))
            V1 = max(vv, key=lambda e: e['size'])
            if not big_enough(p, T1, V1): continue
            res.append(dict(first=min(p['t0'], T1['t0'], V1['t0']), peak=min(p['t2'], T1['t2'], V1['t2']),
                            pip=p, tmot=T1, vib=V1))
    return res

def merge_both(rows4):
    """A well with both Start-type and Stop-type changes gets ONE row; each cell lists its changes
    in time order, separated by ' | ' and labelled Start/Stop."""
    out, by = [], {}
    for r in rows4: by.setdefault(r[0], []).append(r)
    for w, rs in by.items():
        kinds = {r[2].split('-')[0] for r in rs}
        if len(kinds) < 2:
            out += rs; continue
        lab = lambda r: r[2].split('-')[0]
        out.append([w, ' | '.join(f'{r[1]} ({lab(r)})' for r in rs), 'Start + Stop',
                    ' | '.join(f'{lab(r)}: {r[3]}' for r in rs), ' | '.join(f'{lab(r)}: {r[4]}' for r in rs)])
    return out

def fmt(vals, unit, nd):
    return ' → '.join(f'{v:.{nd}f}' for v in vals) + f' {unit}'

def one_well(f):
    """Analyse one well file. Returns (well, status, t0, t1, rows3, rows4); status 'ok' | 'missing'."""
    import pip_vib_events
    well = well_name(f)
    df, ts = read_table(f)
    if df is None or not len(df): return well, 'missing', None, None, [], []
    t0, t1 = str(df[ts].iloc[0]), str(df[ts].iloc[-1])
    cp, ct = find_col(df, 'Press-Pump Intake', 'Pump Intake', 'PIP'), find_col(df, 'Temp-Motor', 'Motor Temp')
    cx, cy = find_col(df, 'Vib-Pump X', 'Vib X', 'X axis'), find_col(df, 'Vib-Pump Y', 'Vib Y', 'Y axis')
    ok = lambda c: c is not None and pd.to_numeric(df[c], errors='coerce').notna().sum() >= 10
    if not (ok(cp) and (ok(cx) or ok(cy))): return well, 'missing', t0, t1, [], []
    vx_, vy_ = (df[cx] if ok(cx) else None), (df[cy] if ok(cy) else None)
    ev3 = combos(df[ts], df[cp], df[ct], vx_, vy_) if ok(ct) else []    # table 3 needs motor temp
    r3, r4 = [], []
    for e in ev3:
        g = lambda d: [float(d[k]) for k in ('v0', 'v1', 'v2', 'v3')]
        r3.append([well, e['first'].strftime('%Y-%m-%dT%H:%M:%S'), e['peak'].strftime('%Y-%m-%dT%H:%M:%S'),
                   fmt(g(e['pip']), 'psi', 0), fmt(g(e['tmot']), '\u00b0F', 1),
                   e['vib']['axis'] + ' ' + fmt(g(e['vib']), 'G', 2)])
    skip = [(x['first'], x['pip']['t3']) for x in ev3]
    for e in pip_vib_events.changes(df[ts], df[cp], vx_, vy_, skip):
        r4.append([well, e['time'].strftime('%Y-%m-%d %H:%M'), e['kind'],
                   f"{e['pip'][0]:.0f} \u2192 {e['pip'][1]:.0f} psi",
                   f"{e['ax']} {e['vib'][0]:.2f} \u2192 {e['vib'][1]:.2f} G"])
    return well, 'ok', t0, t1, r3, r4

def main(src, out):
    files = collect_files(src)
    try:                                                   # use every CPU core; fall back to one
        if os.environ.get('SDS_SINGLE_PROCESS'):
            raise RuntimeError('single process requested')
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(max_workers=max(1, min(4, os.cpu_count() or 1))) as ex:
            res = list(ex.map(one_well, files, chunksize=4))
    except Exception:
        res = [one_well(f) for f in files]
    rows, rows4, missing = [], [], []
    tmins = [r[2] for r in res if r[2]]; tmaxs = [r[3] for r in res if r[3]]
    for well, st, _, _, r3, r4 in res:
        if st == 'missing': missing.append(well)
        rows += r3; rows4 += r4
    rows.sort(key=lambda r: (r[0], r[1])); rows4.sort(key=lambda r: (r[0], r[1]))
    rows4 = merge_both(rows4)
    json.dump(dict(rows=rows, rows4=rows4, missing=missing, wells=len(res), t_min=min(tmins, default=None),
                   t_max=max(tmaxs, default=None)), open(out, 'w'), indent=1)
    print(f'wells {len(res)} | events {len(rows)} | pip+vib {len(rows4)} | missing sensors {missing}')

if __name__ == '__main__':
    if len(sys.argv) != 3: sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
