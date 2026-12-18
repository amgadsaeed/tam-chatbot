"""Tables 1 and 2: last shutdown reason changes and downtime indicator changes.
Usage: python3 -I last_sd.py <zip|folder|file> <out.json>"""
import sys, re, json, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd
from common import collect_files, read_table, find_col, well_name

EXCL = {'Normal', 'SCB Reset', 'No error', 'Emergency stop'}   # removed SD reasons (case-insensitive)
EXCL_L = {e.lower() for e in EXCL}

def runs_of(d, col):
    return d[d[col] != d[col].shift()]

def main(src, out):
    sd, dt, info = [], [], dict(wells=0, unreadable=[], sd_changed=0, no_dt=0, t_min=None, t_max=None)
    for f in collect_files(src):
        df, ts = read_table(f)
        well = well_name(f)
        if df is None: info['unreadable'].append(well); continue
        info['wells'] += 1
        if len(df):
            info['t_min'] = min(filter(None, [info['t_min'], str(df[ts].iloc[0])]))
            info['t_max'] = max(filter(None, [info['t_max'], str(df[ts].iloc[-1])]))
        sdc = find_col(df, 'Shutdown Reason', 'Last Shutdown')
        dtc = find_col(df, 'Downtime Indicator')
        if sdc:
            d = df[[ts, sdc]].dropna()
            d[sdc] = d[sdc].astype(str).str.strip()
            d = d[(d[sdc] != '') & (d[sdc].str.lower() != 'nan')]
            r = runs_of(d, sdc)
            if len(r) >= 2:
                info['sd_changed'] += 1
                r = r[~r[sdc].str.lower().isin(EXCL_L)]
                for i, (_, x) in enumerate(r.iterrows(), 1):
                    v = x[sdc]
                    if re.fullmatch(r'-?\d+(\.\d+)?', v): v = "'" + v
                    sd.append([well, i, x[ts].strftime('%Y-%m-%dT%H:%M:%S'), v])
        if dtc:
            d = df[[ts, dtc]].copy()
            d[dtc] = pd.to_numeric(d[dtc], errors='coerce')
            d = d.dropna()
            if d.empty: info['no_dt'] += 1
            r = runs_of(d, dtc)
            if len(r) >= 2:
                for i, (_, x) in enumerate(r.iterrows(), 1):
                    dt.append([well, i, x[ts].strftime('%Y-%m-%dT%H:%M:%S'), float(x[dtc])])
        else:
            info['no_dt'] += 1
    sd_wells = {r[0] for r in sd}
    dt = [r for r in dt if r[0] not in sd_wells]                 # downtime-only wells
    json.dump(dict(sd=sd, dt=dt, info=info), open(out, 'w'), indent=1)
    print(f"wells {info['wells']} | SD changed {info['sd_changed']} | SD rows {len(sd)} in {len(sd_wells)} wells | "
          f"downtime rows {len(dt)} in {len({r[0] for r in dt})} wells | no DT value {info['no_dt']} | "
          f"window {info['t_min']} -> {info['t_max']} | unreadable {info['unreadable']}")

if __name__ == '__main__':
    if len(sys.argv) != 3: sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
