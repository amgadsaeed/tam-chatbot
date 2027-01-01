"""A picture of the sheet rows a change or a question is about, drawn from the sheet's data (it is not a photo of the
Google page). Cells that would change are yellow, with the value now crossed out and the new value under it."""
from PIL import Image, ImageDraw, ImageFont

WIDEST, PAD, SIZE = 230, 8, 17
INK, GREY, LINE, HEAD, YELLOW, RED, GREEN = "#1f2933", "#6b7785", "#c4cad0", "#e8f0fe", "#fff3b0", "#b42318", "#17692f"


def _font(size):
    try:
        return ImageFont.load_default(size=size)       # comes with Pillow, so it is the same on every computer
    except (TypeError, OSError):
        return ImageFont.load_default()


def _wrap(draw, text, font, width):
    lines = []
    for part in str(text).split("\n"):
        line = ""
        for word in part.replace("/", "/\u200b").replace(" ", " \u200b").split("\u200b"):
            while draw.textlength(word, font=font) > width:            # one very long word
                n = max(1, next((i for i in range(len(word), 0, -1) if draw.textlength(word[:i], font=font) <= width), 1))
                if line:
                    lines.append(line)
                    line = ""
                lines.append(word[:n])
                word = word[n:]
            if line and draw.textlength(line + word, font=font) > width:
                lines.append(line)
                line = ""
            line += word
        lines.append(line)
    return [x.strip() for x in lines if x.strip()]


def draw(recs, path, most=8):
    """Write a JPEG of the rows of these recommendations; (width, height), or None when there is no row to show."""
    rows, new = {}, {}
    for x in recs:
        for r in x.get("rows") or []:
            if r.get("heads") and r.get("cells"):
                rows.setdefault((r["tab"], r["row"]), r)
        if not x.get("choices"):                       # the answers of a question differ: nothing is marked as sure
            for w in x.get("writes") or ([x] if x.get("sets") and "tab" in x else []):
                for s in w["sets"]:
                    if "at" in s:
                        new[(w["tab"], w["row"], s["at"])] = s["new"]
    keys = sorted(rows)[:most]
    if not keys:
        return None
    font, small, title = _font(SIZE), _font(SIZE - 3), _font(SIZE + 3)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    step, blocks = SIZE + 6, []
    for tab in dict.fromkeys(t for t, _ in keys):
        mine = [rows[k] for k in keys if k[0] == tab]
        used = [i for i in range(max(len(r["cells"]) for r in mine) if mine else 0)
                if any(i < len(r["cells"]) and r["cells"][i].strip() for r in mine) or any((tab, r["row"], i) in new for r in mine)]
        used = sorted(set(used) | {i for r in mine for i in range(len(r["heads"])) if r["heads"][i] and any((tab, q["row"], i) in new for q in mine)})
        cells = [[[("Row", INK, 0)]] + [[((mine[0]["heads"] + [""] * 99)[i] or "-", INK, 0)] for i in used]]
        for r in mine:
            line = [[(str(r["row"]), GREY, 0)]]
            for i in used:
                old = r["cells"][i].strip() if i < len(r["cells"]) else ""
                k = (tab, r["row"], i)
                line.append([(old or "(empty)", RED, 1), (new[k].strip(), GREEN, 2)] if k in new else [(old, INK, 0)])
            cells.append(line)
        widths = [min(WIDEST, max(40, *(int(max(probe.textlength(p, font=font) for p in (t.split("\n") or [""]))) for c in col for t, _, _ in c)))
                  for col in zip(*cells)]
        laid = [[[(ln, ink, how) for t, ink, how in c for ln in _wrap(probe, t, font, w)] for c, w in zip(line, widths)] for line in cells]
        highs = [max(1, *(len(c) for c in line)) * step + 2 * PAD for line in laid]
        blocks.append((tab, widths, laid, highs))
    wide = max(sum(w + 2 * PAD for w in b[1]) for b in blocks) + 2 * 16
    high = sum(sum(b[3]) + 46 for b in blocks) + 44
    img = Image.new("RGB", (wide, high), "white")
    d, y = ImageDraw.Draw(img), 12
    for tab, widths, laid, highs in blocks:
        d.text((16, y), tab, font=title, fill=INK)
        y += 30
        for n, (line, h) in enumerate(zip(laid, highs)):
            x = 16
            for c, w in zip(line, widths):
                fill = HEAD if n == 0 else YELLOW if any(how for _, _, how in c) else "white"
                d.rectangle((x, y, x + w + 2 * PAD, y + h), fill=fill, outline=LINE)
                for j, (t, ink, how) in enumerate(c):
                    at = (x + PAD, y + PAD + j * step)
                    d.text(at, t, font=font, fill=ink)
                    if how == 1:
                        d.line((at[0], at[1] + SIZE * 0.62, at[0] + d.textlength(t, font=font), at[1] + SIZE * 0.62), fill=RED, width=2)
                x += w + 2 * PAD
            y += h
        y += 16
    note = "Drawn from the sheet's data." + (" Yellow: crossed out = now, green = after the change." if new else "")
    if len(rows) > most:
        note += f" {len(rows) - most} more row(s) are not shown."
    d.text((16, y + 2), note, font=small, fill=GREY)
    img.save(path, "JPEG", quality=92)
    return img.size


def try_draw(recs, path):
    """The same, but a drawing problem never stops a report or a question."""
    try:
        return draw(recs, path)
    except Exception as e:
        print(f"⚠️ sheet picture failed: {e}")
        return None
