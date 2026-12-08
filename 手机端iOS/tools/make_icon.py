"""生成 iOS App 图标：深色底 + 荧光绿闪电（无 alpha，供 AppIcon 使用）。"""
from PIL import Image, ImageDraw, ImageFilter

S = 1024
TOP = (18, 26, 36)
BOTTOM = (7, 10, 14)
ACCENT = (56, 245, 176)


def gradient(size, top, bottom):
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        t = y / (size - 1)
        r = round(top[0] * (1 - t) + bottom[0] * t)
        g = round(top[1] * (1 - t) + bottom[1] * t)
        b = round(top[2] * (1 - t) + bottom[2] * t)
        for x in range(size):
            px[x, y] = (r, g, b)
    return img


def bolt_points(size, scale=1.0, dx=0.0, dy=0.0):
    pts = [
        (0.585, 0.095),
        (0.295, 0.565),
        (0.470, 0.565),
        (0.405, 0.905),
        (0.715, 0.430),
        (0.530, 0.430),
    ]
    cx = cy = 0.5
    out = []
    for x, y in pts:
        out.append(((cx + (x - cx) * scale + dx) * size, (cy + (y - cy) * scale + dy) * size))
    return out


def main():
    base = gradient(S, TOP, BOTTOM).convert("RGBA")

    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.polygon(bolt_points(S, 1.0), fill=ACCENT + (255,))
    glow = glow.filter(ImageFilter.GaussianBlur(46))
    base = Image.alpha_composite(base, glow)
    base = Image.alpha_composite(base, glow)

    sharp = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sharp)
    sd.polygon(bolt_points(S, 1.0), fill=(236, 255, 248, 255))
    base = Image.alpha_composite(base, sharp)

    # 细描边，避免纯色块在浅色桌面上显得糊
    edge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ed = ImageDraw.Draw(edge)
    ed.line(bolt_points(S, 1.0) + [bolt_points(S, 1.0)[0]], fill=ACCENT + (180,), width=10)
    base = Image.alpha_composite(base, edge)

    base.convert("RGB").save("Icon-1024.png", "PNG")
    print("icon saved", base.size)


if __name__ == "__main__":
    main()
