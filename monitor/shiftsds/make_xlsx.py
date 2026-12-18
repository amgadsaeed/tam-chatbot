"""Excel copy with the same three tables on one sheet.
Usage: python3 -I make_xlsx.py <out_dir>/all.json <out.xlsx>"""
import sys, json
from datetime import datetime as D
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
H = PatternFill('solid', fgColor='F3F3F3'); TF = 'yyyy-mm-dd hh:mm:ss'

def main(d, out):
    wb = Workbook(); ws = wb.active; ws.title = 'Last SD changes'
    r = [0]
    def table(title, header, body, timecols, center=None):
        if title:
            if r[0]: r[0] += 1
            r[0] += 1; ws.cell(r[0], 1, title).font = Font(bold=True, size=12)
        r[0] += 1
        for j, h in enumerate(header, 1):
            c = ws.cell(r[0], j, h); c.fill = H; c.font = Font(bold=True)
        for row in body:
            r[0] += 1
            for j, v in enumerate(row, 1):
                if isinstance(v, str) and v.startswith("'"): v = v[1:]
                if j in timecols: v = D.fromisoformat(v)
                c = ws.cell(r[0], j, v)
                if j in timecols: c.number_format = TF
                if j == center: c.alignment = Alignment(horizontal='center')
    table(None, ['Well', 'Change #', 'First time shown', 'Last SD reason'], d['sd'], {3}, 2)
    table('Downtime indicator changes', ['Well', 'Change #', 'First time shown', 'Downtime indicator'], d['dt'], {3}, 2)
    table('Sensor parameters', ['Well', 'First time shown', 'Peak/low time', 'PIP', 'Motor temp', 'Vibration'],
          d.get('sensor', []), {2, 3})
    table('PIP and vibration changes', ['Well', 'Time', 'Type', 'PIP', 'Vibration'],
          d.get('pipvib', []), set())
    for col, w in zip('ABCDEF', [26, 20, 21, 32, 34, 32]): ws.column_dimensions[col].width = w
    ws.freeze_panes = 'A2'; wb.save(out); print('saved', out)

if __name__ == '__main__':
    if len(sys.argv) != 3: sys.exit(__doc__)
    main(json.load(open(sys.argv[1])), sys.argv[2])
