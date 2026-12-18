"""Shared helpers: open a zip / folder / xlsx / csv safely and read each well's table."""
import os, re, sys, glob, zipfile, tempfile, warnings
import pandas as pd
warnings.filterwarnings('ignore')

def well_name(path):
    n = os.path.basename(path)
    n = re.sub(r'\.(xlsx|xls|csv)$', '', n, flags=re.I)
    n = re.sub(r'_\d{1,2}_\d{1,2}_\d{4}_.*$', '', n)          # drop _MM_DD_YYYY_..._Egypt
    return re.sub(r'^(ESP|HPUMP|HPS)_', '', n, flags=re.I)

_FILES, _TABLES = {}, {}

def collect_files(src):
    if src in _FILES: return _FILES[src]
    _FILES[src] = _collect(src)
    return _FILES[src]

def _collect(src):
    """Return a list of xlsx/csv paths from a zip, folder or single file. Zips go to a new temp folder."""
    if os.path.isdir(src):
        root = src
    elif zipfile.is_zipfile(src):
        root = tempfile.mkdtemp(prefix='espzip_')
        with zipfile.ZipFile(src) as z:
            for m in z.infolist():
                name = m.filename
                if m.is_dir() or name.startswith('/') or '..' in name.replace('\\', '/').split('/'):
                    continue                                           # skip unsafe paths
                if not re.search(r'\.(xlsx|xls|csv)$', name, re.I) or '__MACOSX' in name:
                    continue
                z.extract(m, root)
    elif os.path.isfile(src):
        return [src]
    else:
        sys.exit(f'Input not found: {src}')
    files = [f for f in glob.glob(os.path.join(root, '**', '*'), recursive=True)
             if re.search(r'\.(xlsx|xls|csv)$', f, re.I) and not os.path.basename(f).startswith('~$')]
    if not files:
        sys.exit('No .xlsx/.csv well files found in the input.')
    return sorted(files)

def read_table(f):
    """Cached: each file is read once per run."""
    if f not in _TABLES: _TABLES[f] = _read(f)
    df, ts = _TABLES[f]
    return (df.copy() if df is not None else None), ts

def _read(f):
    """Read one well file; return (df, time column) with time parsed and sorted, or (None, None)."""
    try:
        if f.lower().endswith('.csv'):
            df = pd.read_csv(f)
        else:
            try:                                               # calamine is ~10x faster if installed
                x = pd.ExcelFile(f, engine='calamine')
            except Exception:
                x = pd.ExcelFile(f)
            sh = 'Raw' if 'Raw' in x.sheet_names else x.sheet_names[0]
            df = pd.read_excel(x, sheet_name=sh)
    except Exception as e:
        print(f'WARN cannot read {os.path.basename(f)}: {e}', file=sys.stderr)
        return None, None
    df.columns = [str(c).strip() for c in df.columns]
    ts = next((c for c in df.columns if c.lower().startswith('timestamp') or c.lower() in ('time', 'date time', 'datetime')), None)
    if ts is None:
        print(f'WARN no Timestamp column in {os.path.basename(f)}', file=sys.stderr)
        return None, None
    t = pd.to_datetime(df[ts], format='%m/%d/%Y %H:%M:%S', errors='coerce')
    if t.isna().mean() > 0.5:                                          # other date formats
        t = pd.to_datetime(df[ts], errors='coerce')
    df[ts] = t
    df = df.dropna(subset=[ts]).sort_values(ts).reset_index(drop=True)
    return df, ts

def find_col(df, *keys):
    for k in keys:
        c = next((c for c in df.columns if k.lower() in c.lower()), None)
        if c: return c
    return None
