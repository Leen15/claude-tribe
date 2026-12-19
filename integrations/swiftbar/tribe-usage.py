#!{{PYTHON}}
# <xbar.title>{{LABEL}} usage (claude-tribe)</xbar.title>
# <xbar.author>claude-tribe</xbar.author>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# {{MARKER}}: written by `tribe install` (module swiftbar); edits are overwritten.
# Card rendering needs Pillow; without it the menu shows text only.
import json, datetime, os, io, base64, subprocess

LOGO = "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAAAXNSR0IArs4c6QAAAHhlWElmTU0AKgAAAAgABAEaAAUAAAABAAAAPgEbAAUAAAABAAAARgEoAAMAAAABAAIAAIdpAAQAAAABAAAATgAAAAAAAACQAAAAAQAAAJAAAAABAAOgAQADAAAAAQABAACgAgAEAAAAAQAAACCgAwAEAAAAAQAAACAAAAAAfgvaUgAAAAlwSFlzAAAWJQAAFiUBSVIk8AAAAy5JREFUWAntllmIjlEYx8e+G0smhhIjMVkmCuVGkT2hUHPlUpQtbmxJCskSN9a4kgspN5RlLhQRIsKFbWQJhcky9uX3m3kPp7f5vpn5zBTlX7/vPOc55zznvOc8532/vLz/+kd2YCTrLIPVGdbbBf/oDG0N4r5MlB8JJTVEvIDvKwyqoS2rq2nW1t+NT36beYsjW9Ond4eagYtsFDnBN3CCT1AIQcUY+t2BVsFJWQQ34Cq0hT/WXiKEY9gYRRuT+G9HPhf4IPE7ZkbUVidzG73ewHpwa1UBVIAB30I3ULNB3yErqB341PrkNXhM9dJxeocAp7DDZEsj/+Yk4pLEt5yyCRxO6o732KZAveW53oKwiEfYXrOWcDfxv6fsAVuT+jjKZYkdxq2jnrPaMHIXhGBfsFfAnMi3Hdutt890sE/ofxq7rreMrpk1mSZ3IAT2SF4kdUvrbnXID/s9g+7QYMon0j74DmEh2Up3STWHwVAKG+AITIWcNYmRjyHb5N6eLXAWzJN03034fsmsjbWHygR4CV6fV0mpLU+hEgzSF7LJhd6Dm+BROfY8hOTGrN6iKiP5OUjZHromZT/KjmBCtgYX3AkyybfhGjgA5kGjyDO9A+mtLcdXAo0ms9oj8im9bn6gwiLKsdNZ7xt0BPgadmE5X0m3fyWYXE54DeaBCXYfXEz6yYvxhbMOi7yKbyjUS+Pp/RAM8hFWQSH4XjAp58NuiOUX0eRzjIl4GExC647zgWqV27UTwr0/hz0Q9J8Eg80CvwNDINZMKra/AxeriiDEmljlqeUnn3af2CALIZzfemyD7wIVPkjVterftRT2OVFdrfo1H4wVFh41ZTYLaIr/YEyj7lNch7CN+7HT6oljOPSJGkqxnfwz9I78dTb707MC/B/gUSgXcazKyvzjznlM/otyASZzvdWcEWa+RzI2Gj0K+1JUT5u9cJwBJ/4ACyAnmQ8XYXpqtLnhubZI+a0Og+fg5FdgADS4dhDRCcKRhAk6Y4Rrdxw7zqPQp0FKn+ooeMVihZvi4nwP+E6ImUu9UVVGdCfPxKJ49vTnOG7L1e7AQBM3kypp8Fb8HfoJ5JXvujKwftAAAAAASUVORK5CYII="
TRIBE = "{{TRIBE}}"
ALIAS = "{{ALIAS}}"
LABEL = "{{LABEL}}"

def cd(iso, now):
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
        s = int((t - now).total_seconds())
    except Exception:
        return None
    if s <= 0:
        return "now"
    m = s // 60
    d, h, mm = m // 1440, (m % 1440) // 60, m % 60
    if d: return f"{d}d {h}h"
    if h: return f"{h}h {mm}m"
    return f"{mm}m"

def bar(left):
    n = max(0, min(10, round(left / 10)))
    return "▰" * n + "▱" * (10 - n)

def win(w, now):
    if not isinstance(w, dict) or w.get("usedPercent") is None:
        return None
    left = max(0, min(100, round(100 - float(w["usedPercent"]))))
    reset = cd(w["resetsAt"], now) if w.get("resetsAt") else None
    if reset == "now":
        return left, "resetting"
    return left, (f"Resets in {reset}" if reset else "")

WINDOW_SECONDS = {"Session": 5 * 3600, "Weekly": 7 * 86400}
ORANGE = (217, 119, 87, 255)

def dur(s):
    m = max(0, int(s // 60))
    d, h, mm = m // 1440, (m % 1440) // 60, m % 60
    if d: return f"{d}d {h}h"
    if h: return f"{h}h {mm}m"
    return f"{mm}m"

def is_dark():
    a = os.environ.get("OS_APPEARANCE")
    if a: return a.lower() == "dark"
    try:
        return subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True).stdout.strip() == "Dark"
    except Exception:
        return True

def pace(name, w, now):
    # Returns (expectedLeftPct, detail text) like CodexBar's pace line.
    if not isinstance(w, dict) or w.get("usedPercent") is None or not w.get("resetsAt"):
        return None, ""
    try:
        reset = datetime.datetime.fromisoformat(w["resetsAt"].replace("Z", "+00:00"))
    except Exception:
        return None, ""
    total = WINDOW_SECONDS[name]
    remaining = max(0.0, (reset - now).total_seconds())
    elapsed = max(0.0, total - remaining)
    used = float(w["usedPercent"])
    expected_used = 100.0 * elapsed / total
    diff = round(expected_used - used)
    if diff >= 0:
        return 100 - expected_used, f"{diff}% in reserve · Lasts until reset"
    rate = used / elapsed if elapsed > 0 else 0
    if rate > 0:
        to_empty = (100 - used) / rate
        if to_empty < remaining:
            return 100 - expected_used, f"{-diff}% in deficit · Projected empty in {dur(to_empty)}"
    return 100 - expected_used, f"{-diff}% in deficit · Lasts until reset"

def render_card(d, five, week, now):
    from PIL import Image, ImageDraw, ImageFont
    S = 2
    W, PAD = 290, 2
    dark = is_dark()
    fg = (255, 255, 255, 235) if dark else (0, 0, 0, 225)
    sub = (255, 255, 255, 140) if dark else (0, 0, 0, 130)
    track = (255, 255, 255, 45) if dark else (0, 0, 0, 30)
    sep = (255, 255, 255, 30) if dark else (0, 0, 0, 25)
    def font(size, weight):
        try:
            f = ImageFont.truetype("/System/Library/Fonts/SFNS.ttf", size * S)
            # Axes: Width, Optical Size, GRAD, Weight. Match AppKit: optical size follows the point size.
            wght = {"Regular": 400, "Medium": 510, "Semibold": 590, "Bold": 700}[weight]
            f.set_variation_by_axes([100, max(17, size), 400, wght])
            return f
        except Exception:
            return ImageFont.load_default()
    f_title, f_head, f_small = font(13, "Semibold"), font(13, "Semibold"), font(11, "Regular")
    sections = [("Session", five, d.get("fiveHour")), ("Weekly", week, d.get("sevenDay"))]
    H = 50 + 58 * len(sections) + 34
    img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    def text(x, y, t, f, c, right=False):
        if right:
            x = x - dr.textlength(t, font=f) / S
        dr.text((x * S, y * S), t, font=f, fill=c)
    text(PAD, 4, LABEL, f_title, fg)
    if not d.get("lastAttemptError"):
        text(W - PAD, 6, ALIAS, f_small, sub, right=True)
    ok = d.get("status") == "ok"
    age = d.get("ageSeconds")
    upd = ""
    if isinstance(age, (int, float)):
        m = int(age // 60)
        upd = "Updated just now" if m < 1 else f"Updated {m}m ago"
        nxt = d.get("nextAutoInSeconds")
        if isinstance(nxt, (int, float)):
            upd += " · next update " + ("now" if nxt < 60 else f"in {dur(nxt)}")
    text(PAD, 22, upd, f_small, sub)
    text(W - PAD, 22, "OK" if ok else f"Stale ({d.get('status')})", f_small, (60, 160, 255, 255) if ok else (255, 159, 10, 255), right=True)
    if d.get("lastAttemptError"):
        reason = "rate limited by Anthropic" if d["lastAttemptError"] == "http-429" else d["lastAttemptError"]
        text(W - PAD, 4, f"Refresh failed: {reason}", f_small, (255, 159, 10, 255), right=True)
    dr.line([(PAD * S, 40 * S), ((W - PAD) * S, 40 * S)], fill=sep, width=S)
    y = 48
    for name, w, raw in sections:
        if not w:
            text(PAD, y, f"{name}: n/a", f_head, fg)
            y += 58
            continue
        left, resets = w
        text(PAD, y, f"{name} {left}% left", f_head, fg)
        text(W - PAD, y + 2, resets, f_small, sub, right=True)
        by, bh = y + 21, 6
        x0, x1 = PAD, W - PAD
        dr.rounded_rectangle([x0 * S, by * S, x1 * S, (by + bh) * S], radius=bh * S // 2, fill=track)
        if left > 0:
            fx = x0 + (x1 - x0) * left / 100
            dr.rounded_rectangle([x0 * S, by * S, max(fx, x0 + bh) * S, (by + bh) * S], radius=bh * S // 2, fill=ORANGE)
        exp_left, detail = pace(name, raw, now)
        if exp_left is not None:
            mx = x0 + (x1 - x0) * max(0, min(100, exp_left)) / 100
            mc = (52, 199, 89, 255) if left >= exp_left else (255, 69, 58, 255)
            dr.rectangle([(mx - 1) * S, (by - 2) * S, (mx + 1) * S, (by + bh + 2) * S], fill=mc)
        text(PAD, by + bh + 5, detail, f_small, sub)
        y += 58
    dr.line([(PAD * S, (y - 4) * S), ((W - PAD) * S, (y - 4) * S)], fill=sep, width=S)
    text(PAD, y + 2, "Shown by SwiftBar (menu bar app)", f_small, sub)
    text(PAD, y + 16, "Data: live session (API response headers)" if d.get("source") in ("tap", "statusline") else "Data: Anthropic usage API (cached by tribe)", f_small, sub)
    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(72 * S, 72 * S))
    return base64.b64encode(buf.getvalue()).decode(), W, H

def main():
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        r = subprocess.run([TRIBE, "usage", "--json", "--account", ALIAS], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout)
    except Exception:
        print(f"— | templateImage={LOGO}")
        print("---")
        print(f"{LABEL} | size=13")
        print("Usage not available")
        print(f"Hint: run {TRIBE} usage --account {ALIAS} | font=Menlo size=11")
        print("Refresh | refresh=true")
        return
    status = d.get("status", "unavailable")
    ok = status == "ok"
    five = win(d.get("fiveHour"), now)
    week = win(d.get("sevenDay"), now)
    if five and ok:
        txt = f"{five[0]}%"
        if five[1].startswith("Resets in "):
            txt += f" · in {five[1][10:]}"
        print(f"{txt} | templateImage={LOGO}")
    elif five:
        print(f"{five[0]}% | templateImage={LOGO} color=gray")
    else:
        print(f"— | templateImage={LOGO}")
    print("---")
    try:
        b64, w, h = render_card(d, five, week, now)
        print(f" | image={b64} width={w} height={h} refresh=true")
    except Exception:
        print(f"{LABEL} | size=13")
        for name, w in (("Session", five), ("Weekly", week)):
            print(f"{name} {w[0]}% left — {w[1]}" if w else f"{name}: n/a")
    wait = d.get("nextForceInSeconds") or 0
    if wait > 0:
        print(f"Refresh available in {dur(wait) if wait >= 60 else str(int(wait)) + 's'} | color=gray")
        print("Refresh | refresh=true")
        return
    print(f"Refresh | bash={TRIBE} param1=usage param2=--force param3=--json param4=--account param5={ALIAS} terminal=false refresh=true")

main()
