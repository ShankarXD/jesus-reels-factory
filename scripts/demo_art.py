"""Paints the sample story "Nine Minutes" with code: original characters, no AI and no keys. Real Reels use the picture provider instead.

Because every shape is known, the painter also returns exact face rigs, which the talking-face engine needs."""
import math

import cairocffi as cairo
import cv2
import numpy as np

W, H = 1080, 1920


def rgb(h, k=1.0):
    return tuple(min(1, int(h[i:i + 2], 16) / 255 * k) for i in (0, 2, 4))


def blob(c, pts):
    """Smooth closed curve through points."""
    n = len(pts)
    c.move_to(*pts[0])
    for i in range(n):
        p0, p1, p2, p3 = (pts[(i + k) % n] for k in (-1, 0, 1, 2))
        c.curve_to(p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6, p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6, *p2)
    c.close_path()


def fill(c, color, a=1.0):
    c.set_source_rgba(*rgb(color), a)
    c.fill()


def lit(c, base, warm="ff7a45", cool="1b2c74", x=120):
    """Fills the current path with form light: warm from the left, cool shadow on the right, plus a rim on the lit edge."""
    path = c.copy_path()
    g = cairo.LinearGradient(-x, -40, x, 60)
    g.add_color_stop_rgb(0, *rgb(base, 1.22))
    g.add_color_stop_rgb(.45, *rgb(base))
    b, k = rgb(base), rgb(cool)
    g.add_color_stop_rgb(1, *(p * .42 + q * .5 for p, q in zip(b, k, strict=True)))
    c.set_source(g)
    c.fill()
    c.save()
    c.append_path(path)
    c.clip()
    for w, a in ((26, .18), (13, .38), (5, .8)):
        c.save()
        c.translate(w * .32, w * .1)
        c.append_path(path)
        c.restore()
        c.set_line_width(w)
        g = cairo.LinearGradient(-x, 0, x * .1, 0)
        g.add_color_stop_rgba(0, *rgb(warm), a)
        g.add_color_stop_rgba(1, *rgb(warm), 0)
        c.set_source(g)
        c.stroke()
    c.restore()


CAST = {
    "maya": dict(skin="a9663f", head=[(-66, -104), (0, -120), (66, -104), (88, -40), (80, 34), (54, 92), (20, 120), (-20, 120), (-54, 92), (-80, 34), (-88, -40)],
                 ear=86, brow="1d1113", iris="4d2a17", eye=(35, -10, 23, 17), nose=(15, 16, "9a5636"), mouth=(74, 27), chin=120, jacket="1f8f8c", shirt="17706f", wide=172),
    "jesus": dict(skin="b9794f", head=[(-66, -104), (0, -120), (66, -104), (92, -40), (94, 30), (74, 92), (35, 122), (-35, 122), (-74, 92), (-94, 30), (-92, -40)],
                  ear=96, brow="2b1a14", iris="a8641f", eye=(37, -12, 23, 17), nose=(22, 22, "a9663f"), mouth=(70, 29), chin=138, jacket="b04a2c", shirt="d9cbb0", wide=195),
    "omar": dict(skin="6d4029", head=[(-54, -112), (0, -126), (54, -112), (72, -50), (70, 30), (52, 96), (22, 126), (-22, 126), (-52, 96), (-70, 30), (-72, -50)],
                 ear=74, brow="120c0f", iris="2c1a12", eye=(31, -12, 21, 20), nose=(20, 20, "5f3622"), mouth=(78, 26), chin=126, jacket="24386f", shirt="e9ecef", wide=165),
    "jonas": dict(skin="d3a083", head=[(-78, -100), (0, -116), (78, -100), (100, -40), (106, 40), (90, 104), (44, 130), (-44, 130), (-90, 104), (-106, 40), (-100, -40)],
                  ear=102, brow="8d8a88", iris="4b86b8", eye=(38, -8, 20, 13), nose=(27, 22, "c98b70"), mouth=(74, 30), chin=128, jacket="b9cfd6", shirt="d8e6ea", wide=200)}


def person(c, who, x, y, s, look=(0, 0), brows=0.0, lids=.18, smile=0.0, tears=0, arms=None, mask=False):
    """Draws one character with the head centre at x, y. Returns its rig in picture fractions."""
    k = CAST[who]
    c.save()
    c.translate(x, y)
    c.scale(s, s)
    w = k["wide"]
    if who == "jesus":                                            # hair behind the head
        for a in range(0, 24):
            t = math.pi * (1.02 + a / 23 * .96) if a < 14 else 0
            px, py = (112 * math.cos(t), 112 * math.sin(t) + 4) if a < 14 else ((-1) ** a * (104 + a % 3 * 7), -20 + (a - 14) // 2 * 27)
            c.arc(px, py, 33 + a % 3 * 4, 0, 7)
            lit(c, "38211a", x=130)
    c.rectangle(-40, 80, 80, 90)
    fill(c, k["skin"], 1)
    c.rectangle(-40, 118, 80, 34)
    fill(c, "2a1420", .45)
    blob(c, [(-52, 150), (-w * .78, 182), (-w * 1.04, 300), (-w * 1.12, 560), (-w * 1.1, 1250), (w * 1.1, 1250), (w * 1.12, 560), (w * 1.04, 300), (w * .78, 182), (52, 150)])
    lit(c, k["shirt"] if who == "jesus" else k["jacket"], x=w)
    if who == "jesus":                                            # shawl
        blob(c, [(-56, 138), (-w * .9, 190), (-w * 1.12, 420), (-w * 1.08, 900), (-w * .5, 880), (-w * .42, 420), (-34, 214)])
        lit(c, k["jacket"], x=w)
        blob(c, [(56, 138), (w * .9, 190), (w * 1.12, 420), (w * 1.08, 700), (w * .62, 720), (w * .46, 400), (34, 214)])
        lit(c, k["jacket"], x=w)
    else:
        blob(c, [(-50, 146), (0, 214), (50, 146), (62, 176), (20, 420), (-20, 420), (-62, 176)])
        lit(c, k["shirt"], x=80)
        c.set_line_width(6)
        c.move_to(0, 330)
        c.line_to(0, 1100)
        c.set_source_rgba(*rgb("20101c"), .45)
        c.stroke()
    for sx in (-1, 1):
        if True:
            blob(c, [(sx * (k["ear"] - 10), -34), (sx * (k["ear"] + 20), -30), (sx * (k["ear"] + 20), 14), (sx * (k["ear"] - 6), 34)])
            lit(c, k["skin"])
    blob(c, k["head"])
    lit(c, k["skin"])
    for sx in (-1, 1):                                            # cheeks
        g = cairo.RadialGradient(sx * 62, 42, 2, sx * 62, 42, 40)
        g.add_color_stop_rgba(0, *rgb("e0553f"), .34)
        g.add_color_stop_rgba(1, *rgb("e0553f"), 0)
        c.set_source(g)
        c.arc(sx * 62, 42, 40, 0, 7)
        c.fill()
    my, mw = k["mouth"]
    if who == "jesus":                                            # beard around the mouth
        blob(c, [(-96, 0), (-78, 34), (-40, 44), (0, 40), (40, 44), (78, 34), (96, 0), (100, 72), (72, 138), (0, 166), (-72, 138), (-100, 72)])
        lit(c, "38211a")
        blob(c, [(-mw - 13, my + 2), (0, my - 13), (mw + 13, my + 2), (0, my + 19)])
        fill(c, "a5563f", .92)
    # nose
    nw, nh, col = k["nose"]
    blob(c, [(-nw * .45, -14), (nw * .45, -14), (nw, 24), (nw * .6, 24 + nh * .7), (-nw * .6, 24 + nh * .7), (-nw, 24)])
    lit(c, col, x=50)
    c.arc(-nw * .35, 22, nw * .22, 0, 7)
    fill(c, "ffd9b0", .5)
    if who == "omar":
        blob(c, [(0, 58), (24, 58), (38, 70), (20, 67), (0, 66), (-20, 67), (-38, 70), (-24, 58)])
        fill(c, "17100f")
    if who == "jonas":                                            # stubble
        for a in range(150):
            t, r = a * 2.4, 1 - (a % 13) / 26
            px, py = 84 * r * math.cos(t), 84 + 40 * r * math.sin(t)
            if abs(px) > 34 or py > 92 or py < 60:
                c.arc(px, py, 1.7, 0, 7)
                fill(c, "8d8a88", .7)
    if who == "ray":
        blob(c, [(0, 44), (36, 46), (64, 66), (34, 63), (0, 60), (-34, 63), (-64, 66), (-36, 46)])
        lit(c, "e8e6e2", cool="5a6ea8")
    ex, ey, rx, ry = k["eye"]
    for sx in (-1, 1):
        c.save()
        c.translate(sx * ex, ey)
        c.save()
        c.scale(rx, ry)
        c.arc(0, 0, 1, 0, 7)
        c.restore()
        path = c.copy_path()
        fill(c, "fbf2e2")
        c.append_path(path)
        c.clip()
        ix, iy, r = look[0] * rx * .4, look[1] * ry * .4, ry * .74
        for rr, cc in ((r, k["iris"]), (r * .55, "0d0708")):
            c.arc(ix, iy, rr, 0, 7)
            fill(c, cc)
        c.arc(ix - r * .35, iy - r * .4, r * .24, 0, 7)
        fill(c, "ffffff")
        c.rectangle(-rx - 2, -ry - 2, 2 * rx + 4, 2 * ry * lids + 2)      # upper lid
        fill(c, k["skin"])
        c.rectangle(-rx, -ry + 2 * ry * lids - 1.5, 2 * rx, 4.5)
        fill(c, "24100f", .85)
        if tears:
            c.rectangle(-rx, ry * .62, 2 * rx, ry)
            fill(c, "cfeaff", .75)
        c.restore()
        c.set_line_width(3)
        c.arc(sx * ex, ey + 4, rx + 6, .5, 2.6)
        c.set_source_rgba(*rgb("4a1c22"), .35)
        c.stroke()
        th = .55 if who == "maya" else 1
        by = ey - ry - 15                                          # brows: inner end up = worried
        blob(c, [(sx * (ex - rx - 2), by - 8 * brows - 5), (sx * ex, by - 9), (sx * (ex + rx + 9), by + 7 * brows + 3), (sx * (ex + rx + 6), by + 7 * brows + 3 + 10 * th),
                 (sx * ex, by - 9 + 13 * th), (sx * (ex - rx), by - 8 * brows - 5 + 14 * th)])
        fill(c, k["brow"])
    if who == "maya":
        blob(c, [(-mw - 3, my), (-mw * .4, my - 12), (0, my - 8), (mw * .4, my - 12), (mw + 3, my), (mw * .5, my + 14), (-mw * .5, my + 14)])
        fill(c, "a83c44", .95)
        for sx in (-1, 1):
            c.arc(sx * 60, 40, 22, 0, 7)
            fill(c, "e0553f", .13)
    c.set_line_width(4.6)                                          # closed lips
    c.set_line_cap(1)
    c.move_to(-mw, my - 6 * smile)
    c.curve_to(-mw * .4, my + 5 * smile, mw * .4, my + 5 * smile, mw, my - 6 * smile)
    c.set_source_rgb(*rgb("2a0f12"))
    c.stroke()
    if tears > 1:                                                 # rolling tears
        for sx in (-1, 1):
            c.move_to(sx * (ex + 4), ey + ry)
            c.curve_to(sx * (ex + 14), ey + 40, sx * (ex + 8), ey + 60, sx * (ex + 12), ey + 88)
            c.set_line_width(6)
            c.set_source_rgba(*rgb("dff3ff"), .75)
            c.stroke()
            c.arc(sx * (ex + 12), ey + 90, 5.5, 0, 7)
            fill(c, "f4fbff", .95)
    # hair in front
    if who == "jesus":
        for a in range(9):
            t = math.pi * (1.1 + a / 8 * .8)
            c.arc(86 * math.cos(t), 78 * math.sin(t) - 38, 27 + a % 2 * 5, 0, 7)
            lit(c, "3d241b")
    elif who == "maya":
        blob(c, [(-90, -34), (-94, -96), (-50, -146), (0, -156), (50, -146), (94, -96), (90, -34), (62, -70), (0, -84), (-62, -70)])
        lit(c, "1f8f8c")
        for sx in (-1, 1):
            blob(c, [(sx * 70, -74), (sx * 100, -50), (sx * 108, 20), (sx * 96, 96), (sx * 70, 120), (sx * 84, 60), (sx * 78, 0)])
            lit(c, "3a1c16")
            c.arc(sx * 82, 74, 6, 0, 7)
            fill(c, "ffd27a")
            for q in range(4):                                    # lashes
                c.move_to(sx * (ex + rx - 2 - q * 5), ey - ry * .5 + ry * lids * 1.1 - q * 2.5)
                c.rel_line_to(sx * (10 - q * 2), -7)
                c.set_line_width(3.4)
                c.set_source_rgb(*rgb("170b0c"))
                c.stroke()
        if mask:
            blob(c, [(-58, 104), (0, 98), (58, 104), (50, 150), (0, 166), (-50, 150)])
            lit(c, "bfe6ea")
    elif who == "omar":
        blob(c, [(-76, -40), (-70, -104), (-28, -142), (28, -142), (70, -104), (76, -40), (58, -78), (0, -94), (-58, -78)])
        lit(c, "17131a", cool="2c4aa0")
    else:
        blob(c, [(-104, -44), (-90, -112), (0, -136), (90, -112), (104, -44), (60, -62), (0, -68), (-60, -62)])
        lit(c, "eef0ee")
        for q in range(3):
            c.move_to(-98, -58 - q * 20)
            c.curve_to(-30, -88 - q * 17, 40, -76 - q * 18, 98, -64 - q * 18)
            c.set_line_width(2.5)
            c.set_source_rgba(*rgb("6f7f8d"), .55)
            c.stroke()
        c.arc(46, -88, 13, 0, 7)
        fill(c, "d9a59a", .6)
    if arms:
        arms(c)
    c.restore()

    def fx(v): return (x + v * s) / W
    def fy(v): return (y + v * s) / H
    return {"key": who, "mouth": [fx(0), fy(my), 2 * mw * s / W, 0], "chin": fy(k["chin"]), "face": [fx(0), fy(0), 112 * s / W, 135 * s / H],
            "eyes": [[fx(sx * ex), fy(ey), rx * s / W, ry * s / H] for sx in (-1, 1)]}


def bracelet(c, x, y, s):
    """Raised fist with Danny's hospital bracelet."""
    c.save()
    c.translate(x, y)
    c.scale(s, s)
    blob(c, [(-34, 60), (34, 60), (46, 320), (-46, 320)])
    lit(c, CAST["maya"]["skin"], x=60)
    blob(c, [(-50, -34), (-20, -56), (24, -54), (52, -28), (50, 34), (24, 66), (-28, 66), (-52, 30)])
    lit(c, CAST["maya"]["skin"], x=60)
    for q in range(3):
        c.move_to(-26 + q * 24, -50)
        c.rel_curve_to(4, 20, 2, 36, -2, 48)
        c.set_line_width(3)
        c.set_source_rgba(*rgb("4a1c14"), .5)
        c.stroke()
    blob(c, [(-42, 92), (0, 100), (42, 92), (46, 130), (0, 140), (-46, 130)])
    lit(c, "2f6fd0", x=60)
    c.rectangle(-17, 104, 34, 22)
    fill(c, "f4f1e6")
    c.restore()


def bucket(c, x, y, s):
    c.save()
    c.translate(x, y)
    c.scale(s, s)
    c.move_to(20, -330)
    c.line_to(-14, 10)
    c.set_line_width(11)
    c.set_source_rgb(*rgb("b9854f"))
    c.stroke()
    blob(c, [(-70, -20), (70, -20), (56, 90), (-56, 90)])
    lit(c, "f0b41c", x=80)
    c.restore()


def corridor(c, seed, zoom=1.0, flash=0.0):
    """Hospital corridor in a storm: red operating-room doors, tall wet windows, long reflections."""
    rng = np.random.default_rng(seed)
    c.set_source_rgb(*rgb("0d1533"))
    c.paint()
    c.save()
    c.translate(W / 2, 760)
    c.scale(zoom, zoom)
    c.translate(-W / 2, -760)
    g = cairo.LinearGradient(0, 0, W, 0)
    for p, col in ((0, "17306b"), (.5, "132049"), (1, "3a1230")):
        g.add_color_stop_rgb(p, *rgb(col))
    c.rectangle(-900, -500, 2900, 1700)
    c.set_source(g)
    c.fill()
    for x in (-420, -150, 120):                                    # windows
        c.rectangle(x, 40, 210, 860)
        g = cairo.LinearGradient(0, 40, 0, 900)
        g.add_color_stop_rgb(0, *rgb("6fa8ff" if flash else "2b5cb8", 1 + flash))
        g.add_color_stop_rgb(1, *rgb("20408f", 1 + flash))
        c.set_source(g)
        c.fill()
        for _ in range(34):
            px, py = x + rng.uniform(8, 200), rng.uniform(50, 860)
            c.move_to(px, py)
            c.rel_line_to(-6, rng.uniform(18, 60))
        c.set_line_width(3)
        c.set_source_rgba(.85, .93, 1, .35)
        c.stroke()
        if flash and x == 120:
            c.move_to(x + 130, 40)
            for dx, dy in ((-40, 150), (46, 70), (-60, 190), (30, 60), (-34, 170)):
                c.rel_line_to(dx, dy)
            c.set_line_width(9)
            c.set_source_rgb(1, 1, .92)
            c.stroke()
        c.rectangle(x, 40, 210, 860)
        c.set_line_width(16)
        c.set_source_rgb(*rgb("0a1230"))
        c.stroke()
    for x in (560, 830):                                           # doors
        c.rectangle(x, 170, 258, 1080)
        g = cairo.LinearGradient(x, 170, x + 258, 1250)
        g.add_color_stop_rgb(0, *rgb("8f2430"))
        g.add_color_stop_rgb(1, *rgb("4a1024"))
        c.set_source(g)
        c.fill()
        c.arc(x + 129, 470, 78, 0, 7)
        g = cairo.RadialGradient(x + 129, 470, 6, x + 129, 470, 80)
        g.add_color_stop_rgb(0, *rgb("ffd08a"))
        g.add_color_stop_rgb(1, *rgb("ff4d2e"))
        c.set_source(g)
        c.fill()
        c.rectangle(x + (196 if x < 700 else 26), 760, 34, 150)
        fill(c, "c9a27a")
    c.arc(824, 96, 34, 0, 7)
    fill(c, "ff3b2e")
    for r in (90, 170, 280):
        c.arc(824, 96, r, 0, 7)
        fill(c, "ff3b2e", .10)
    g = cairo.LinearGradient(0, 1250, 0, 1950)
    g.add_color_stop_rgb(0, *rgb("1b2350"))
    g.add_color_stop_rgb(1, *rgb("0a0f28"))
    c.rectangle(-900, 1250, 2900, 1400)
    c.set_source(g)
    c.fill()
    for x, w, col, a in ((560, 500, "ff4d2e", .30), (640, 110, "ffb070", .35), (910, 110, "ffb070", .35), (-150, 200, "4d8dff", .28), (120, 200, "4d8dff", .30)):
        c.move_to(x, 1250)
        c.line_to(x + w, 1250)
        c.line_to(x + w * 1.25, 1950)
        c.line_to(x - w * .25, 1950)
        fill(c, col, a)
    c.restore()


def ward(c, seed, zoom=1.0):
    rng = np.random.default_rng(seed)
    g = cairo.LinearGradient(0, 0, W, H)
    for p, col in ((0, "1d4a55"), (.55, "23365e"), (1, "2a1b3f")):
        g.add_color_stop_rgb(p, *rgb(col))
    c.set_source(g)
    c.paint()
    c.save()
    c.translate(W / 2, 760)
    c.scale(zoom, zoom)
    c.translate(-W / 2, -760)
    c.rectangle(80, 120, 420, 640)
    fill(c, "24509c")
    for _ in range(80):
        c.move_to(rng.uniform(90, 490), rng.uniform(130, 720))
        c.rel_line_to(-6, rng.uniform(16, 50))
    c.set_line_width(3)
    c.set_source_rgba(.85, .93, 1, .35)
    c.stroke()
    c.rectangle(80, 120, 420, 640)
    c.set_line_width(20)
    c.set_source_rgb(*rgb("14304a"))
    c.stroke()
    for r, a in ((60, .9), (150, .25), (300, .16), (470, .10)):
        c.arc(880, 420, r, 0, 7)
        fill(c, "ffc070", a)
    c.rectangle(640, 700, 190, 130)
    fill(c, "0c1c22")
    c.move_to(650, 770)
    for dx, dy in ((40, 0), (12, -38), (16, 70), (14, -46), (16, 14), (72, 0)):
        c.rel_line_to(dx, dy)
    c.set_line_width(6)
    c.set_source_rgb(*rgb("62ff9e"))
    c.stroke()
    c.rectangle(-700, 1330, 2600, 1300)
    fill(c, "1a1734")
    c.restore()


def paint(im, seed):
    """Brush texture: wobbly edges, directional strokes and a little grain, so nothing looks like clean vector art."""
    rng = np.random.default_rng(seed)
    def noise(sx, sy, k=1): return cv2.GaussianBlur(cv2.resize(rng.standard_normal((H // k, W // k)).astype(np.float32), (W, H)), (0, 0), sigmaX=sx, sigmaY=sy)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    a, b, f1, f2 = noise(9, 9), noise(9, 9), noise(2.2, 2.2), noise(2.2, 2.2)
    im = cv2.remap(im, xx + a / a.std() * 1.7 + f1 / f1.std() * 1.1, yy + b / b.std() * 1.7 + f2 / f2.std() * 1.1, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
    s1, s2 = noise(26, 1.7), noise(2.2, 18)
    tex = .040 * s1 / s1.std() + .024 * s2 / s2.std() + .018 * rng.standard_normal((H, W)).astype(np.float32)
    return np.clip(im.astype(np.float32) * (1 + tex)[..., None], 0, 255).astype(np.uint8)


def canvas():
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
    return s, cairo.Context(s)


def layer(draw):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    draw(cairo.Context(s))
    return np.frombuffer(bytes(s.get_data()), np.uint8).reshape(H, W, 4)


def shot(i: int, out):
    """Paints scene i (from 0) of the sample story. Returns the face rigs."""
    rigs = []
    zoom, blur = {0: (1, 2, 0), 9: (1, 5, 0), 15: (1, 2, 0)}.get(i, (1.55, 12, 0))[:2]
    s, c = canvas()
    ward(c, i, zoom) if i >= 13 else corridor(c, i, zoom, .5 if i in (0, 4, 9) else 0)
    bg = np.frombuffer(bytes(s.get_data()), np.uint8).reshape(H, W, 4)[..., :3]
    bg = cv2.GaussianBlur(bg, (0, 0), blur)
    if blur > 4:
        bg = cv2.add(bg, cv2.multiply(cv2.GaussianBlur(np.where(bg.max(2, keepdims=True) > 150, bg, 0).astype(np.uint8), (0, 0), 45), .6))

    def draw(c):
        P = lambda *a, **k: rigs.append(person(c, *a, **k))  # noqa: E731
        if i == 0:
            bucket(c, 960, 1330, 1.25)
            P("maya", 330, 800, 1.22, look=(.2, .7), brows=-1.0, lids=.24)
            P("jesus", 760, 830, 1.14, look=(-.9, 0), brows=.4)
        elif i == 1:
            P("jesus", 545, 720, 3.0, look=(-.35, 0), brows=.25, lids=.14)
        elif i == 2:
            P("maya", 535, 740, 3.3, look=(0, .2), brows=-1.1, lids=.3)
        elif i == 4:
            P("maya", 560, 700, 2.7, look=(.7, 0), brows=-1.9, lids=.10, tears=1)
        elif i == 6:
            P("maya", 610, 700, 2.75, look=(-.7, .9), brows=1.3, lids=.36, tears=1)
            bracelet(c, 215, 1010, 2.3)
        elif i == 9:
            bucket(c, 215, 1120, .8)
            P("jesus", 330, 700, .72, look=(.6, 0), brows=.3)
            P("maya", 640, 740, 1.85, look=(0, 0), brows=-1.4, lids=.12, mask=True)
        elif i == 10:
            P("omar", 540, 720, 2.75, look=(0, 0), brows=1.2, lids=.02)
        elif i == 11:
            P("maya", 545, 740, 3.35, look=(0, 0), brows=1.5, lids=0, tears=1, mask=True)
        elif i == 13:
            blob(c, [(60, 480), (540, 400), (1020, 480), (1060, 900), (980, 1240), (100, 1240), (20, 900)])
            lit(c, "e6edf0", x=500)
            P("jonas", 540, 760, 2.85, look=(0, -.2), brows=1.0, lids=.36, smile=1.2, tears=1)
        elif i == 14:
            P("maya", 540, 730, 3.3, look=(-.2, .8), brows=1.4, lids=.34, smile=1.3, tears=2)
        else:
            bucket(c, 965, 1250, .95)
            blob(c, [(-40, 760), (330, 700), (420, 900), (400, 1120), (-40, 1120)])
            lit(c, "e6edf0", x=300)
            P("jonas", 235, 880, 1.02, look=(.9, 0), brows=.8, lids=.35, smile=1.2)
            P("maya", 610, 800, 1.2, look=(-.9, .4), brows=1.1, lids=.36, smile=1.2, tears=2)
            blob(c, [(-60, 1130), (420, 1090), (860, 1180), (900, 1500), (880, 1920), (-60, 1920)])
            lit(c, "8fb4c9", x=520)
            for sx, who in ((400, "jonas"), (452, "maya")):
                blob(c, [(sx - 44, 1060), (sx + 34, 1044), (sx + 60, 1090), (sx + 30, 1138), (sx - 40, 1132)])
                lit(c, CAST[who]["skin"], x=500)
    fg = layer(draw)
    a = fg[..., 3:].astype(np.float32) / 255
    im = (fg[..., :3] + bg * (1 - a)).clip(0, 255).astype(np.uint8)
    cv2.imwrite(str(out), paint(im, i), [1, 95])
    return rigs


if __name__ == "__main__":
    ims = []
    for n in (0, 1, 2, 4, 6, 9, 10, 11, 13, 14, 15):
        shot(n, f"/tmp/art{n}.jpg")
        ims.append(cv2.resize(cv2.imread(f"/tmp/art{n}.jpg"), (300, 533), interpolation=cv2.INTER_AREA))
    cv2.imwrite("/tmp/art.jpg", np.vstack([np.hstack(ims[:6]), np.hstack(ims[6:] + [ims[0] * 0])]))
