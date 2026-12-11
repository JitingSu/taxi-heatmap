"""Render reproducible PNGs from the formal-bounded aggregate.

Usage: python figures/plot_results.py PATH_TO_RESULTS/formal-bounded
Requires Pillow and a font covering Simplified Chinese.
"""

import argparse
import csv
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


COLORS = {"A": "#25374b", "B": "#0072b2", "C": "#c65300", "D": "#008663"}
VARIANTS = {"A": "基线", "B": "仅合并查询", "C": "仅联合索引", "D": "组合优化"}
FOREGROUND = "#172434"
MUTED = "#445367"
GRID = "#e1e6eb"
AXIS = "#68788c"
SLO = "#8b4763"
SCALE = 2


class Figure:
    def __init__(self, width, height, font_path, bold_path):
        self.image = Image.new("RGB", (width * SCALE, height * SCALE), "white")
        self.draw = ImageDraw.Draw(self.image)
        self.font_paths = (font_path, bold_path)
        self.fonts = {}

    def text(self, x, y, text, *, size=16, color=FOREGROUND, anchor="lm", bold=False):
        key = (size, bold)
        if key not in self.fonts:
            self.fonts[key] = ImageFont.truetype(self.font_paths[bold], size * SCALE)
        self.draw.text(
            (x * SCALE, y * SCALE), text, fill=color, font=self.fonts[key], anchor=anchor
        )

    def line(self, points, color, width=1):
        self.draw.line([(x * SCALE, y * SCALE) for x, y in points], fill=color, width=round(width * SCALE))

    def circle(self, x, y, radius, color):
        self.draw.ellipse(
            tuple(value * SCALE for value in (x - radius, y - radius, x + radius, y + radius)),
            fill=color,
        )

    def marker(self, x, y, variant):
        color = COLORS[variant]
        self.circle(x, y, 7, "#ffffff")
        if variant == "A":
            self.circle(x, y, 4.8, color)
            return
        points = {
            "B": [(-4.6, -4.6), (4.6, -4.6), (4.6, 4.6), (-4.6, 4.6)],
            "C": [(0, -5.8), (5.4, 4.3), (-5.4, 4.3)],
            "D": [(0, -6.3), (6.3, 0), (0, 6.3), (-6.3, 0)],
        }[variant]
        self.draw.polygon([((x + dx) * SCALE, (y + dy) * SCALE) for dx, dy in points], fill=color)

    def dash(self, left, right, y, color):
        for start in range(left, right, 13):
            self.line([(start, y), (min(start + 7, right), y)], color, 1.5)

    def save(self, path):
        self.image.save(path, dpi=(300, 300), optimize=True)


def lighter(hex_color):
    rgb = [int(hex_color[index:index + 2], 16) for index in (1, 3, 5)]
    return tuple(round(channel * 0.53 + 255 * 0.47) for channel in rgb)


def read_aggregate(path):
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    return {(row["variant"], int(row["offered_rps"])): row for row in rows}


def estimate(row, suffix, factor=1):
    values = [row[f"{stat}_{suffix}"] for stat in ("min", "median", "max")]
    if all(values):
        return tuple(float(value) * factor for value in values)
    return None


def log_percent(percent):
    return percent / 0.1 if percent <= 0.1 else 1 + math.log10(percent / 0.1)


def line_panel(figure, rows, rates, *, left, right, label, ticks, transform, metric, factor, limit):
    top, bottom = 164, 445
    scaled_low, scaled_high = transform(ticks[0]), transform(ticks[-1])
    raw_positions = [math.log2(rate) for rate in rates]
    x_first, x_last = left + 40, right - 40

    def pos_x(index):
        fraction = (raw_positions[index] - raw_positions[0]) / (raw_positions[-1] - raw_positions[0])
        return x_first + (x_last - x_first) * fraction

    def pos_y(value):
        return bottom - (bottom - top) * (transform(value) - scaled_low) / (scaled_high - scaled_low)

    figure.text(left, top - 32, label, size=20, bold=True)
    for tick in ticks:
        y = pos_y(tick)
        figure.line([(left, y), (right, y)], GRID)
        figure.text(left - 11, y, f"{tick:g}", size=14, color=MUTED, anchor="rm")
    for index, rate in enumerate(rates):
        x = pos_x(index)
        figure.line([(x, top), (x, bottom)], GRID, 0.65)
        figure.text(x, bottom + 22, str(rate), size=15, color=MUTED, anchor="mm")
    figure.line([(left, top), (left, bottom), (right, bottom)], AXIS)
    figure.dash(left, right, pos_y(limit), SLO)
    figure.text(left + 6, pos_y(limit) - 14, f"SLO {limit:g}" + ("%" if factor == 100 else " ms"),
                size=13, color=SLO)

    for variant_index, variant in enumerate(VARIANTS):
        previous = None
        for index, rate in enumerate(rates):
            values = estimate(rows[(variant, rate)], metric, factor)
            if values is None:
                previous = None
                continue
            low, center, high = values
            x = pos_x(index) + (variant_index - 1.5) * 14
            y = pos_y(center)
            faded = lighter(COLORS[variant])
            figure.line([(x, pos_y(low)), (x, pos_y(high))], faded, 1.7)
            for bound in (low, high):
                figure.line([(x - 4, pos_y(bound)), (x + 4, pos_y(bound))], faded, 1.7)
            if previous is not None:
                figure.line([previous, (x, y)], COLORS[variant], 1.8)
            figure.marker(x, y, variant)
            previous = (x, y)
    figure.text((left + right) / 2, bottom + 50, "目标请求到达率（请求/秒）", size=16, anchor="mm")


def plot_slo(rows, config, output, regular_font, bold_font):
    figure = Figure(1140, 570, regular_font, bold_font)
    figure.text(37, 37, "四种配置的请求延迟与失败率", size=30, bold=True)
    for index, (variant, label) in enumerate(VARIANTS.items()):
        x = 45 + index * 205
        figure.line([(x - 8, 90), (x + 18, 90)], COLORS[variant], 2)
        figure.marker(x + 5, 90, variant)
        figure.text(x + 27, 90, f"{variant}  {label}", size=17)
    rates = config["rates"]
    line_panel(
        figure, rows, rates, left=82, right=527, label="a  成功请求 p95（ms，对数）",
        ticks=[5, 10, 20, 50, 100, 200, 500], transform=math.log10,
        metric="p95_ms", factor=1, limit=config["p95_ms"],
    )
    line_panel(
        figure, rows, rates, left=637, right=1092, label="b  失败率（%，分段刻度）",
        ticks=[0, 0.1, 1, 10, 100], transform=log_percent,
        metric="failure_rate", factor=100, limit=config["max_failure"] * 100,
    )
    rounds = config["rounds"]
    figure.text(37, 530, f"点为 {rounds} 轮中位数，误差线为最小至最大值。同档的点略作水平错位。",
                size=15, color=MUTED)
    figure.text(37, 554, "右轴在 0–0.1% 区间按线性刻度，0.1% 以上按对数刻度。", size=15, color=MUTED)
    figure.save(output / "slo-curves.png")


WINDOWS = {
    "1h": ("#0072b2", "1 小时窗"),
    "24h": ("#c65300", "24 小时窗"),
}


def plot_windows(rows, config, rate, output, regular_font, bold_font):
    figure = Figure(1000, 512, regular_font, bold_font)
    figure.text(35, 34, f"{rate} 请求/秒下两类时间窗的查询延迟", size=28, bold=True)
    for index, (color, label) in enumerate(WINDOWS.values()):
        x = 44 + index * 170
        figure.line([(x, 80), (x + 30, 80)], lighter(color), 2)
        figure.circle(x + 15, 80, 4.5, color)
        figure.text(x + 40, 80, label, size=17)

    left, right, top, bottom = 200, 931, 118, 405
    ticks = range(0, 181, 20)

    def pos_x(value):
        return left + (right - left) * value / ticks[-1]

    for tick in ticks:
        x = pos_x(tick)
        figure.line([(x, top), (x, bottom)], GRID)
        figure.text(x, bottom + 22, str(tick), size=15, color=MUTED, anchor="mm")
    for index, (variant, label) in enumerate(VARIANTS.items()):
        row_center = top + 35 + index * 65
        figure.text(left - 20, row_center, f"{variant}  {label}", size=18, anchor="rm")
        if index < len(VARIANTS) - 1:
            figure.line([(left, row_center + 32), (right, row_center + 32)], GRID, 0.7)
        for window_index, (window, (color, _)) in enumerate(WINDOWS.items()):
            values = estimate(rows[(variant, rate)], f"p95_{window}_ms")
            if values is None:
                continue
            low, center, high = values
            y = row_center + (window_index - 0.5) * 23
            figure.line([(pos_x(low), y), (pos_x(high), y)], lighter(color), 2.2)
            for bound in (low, high):
                figure.line([(pos_x(bound), y - 4), (pos_x(bound), y + 4)], lighter(color), 1.5)
            figure.circle(pos_x(center), y, 5, color)
            figure.text(pos_x(high) + 13, y, f"{center:g}", size=15, color=color)
    figure.line([(left, bottom), (right, bottom)], AXIS)
    figure.text((left + right) / 2, bottom + 52, "成功请求 p95（ms）", size=17, anchor="mm")
    figure.text(35, 489, f"点为 {config['rounds']} 轮中位数，误差线为最小至最大值。", size=15, color=MUTED)
    figure.save(output / f"window-p95-{rate}.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="directory containing aggregate.csv and config.json")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--font", type=Path, help="path to a CJK TrueType or OpenType font")
    parser.add_argument("--bold-font", type=Path, help="optional CJK font for headings")
    args = parser.parse_args()

    font = args.font or next(
        (candidate for candidate in (
            Path("/System/Library/Fonts/STHeiti Light.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ) if candidate.is_file()),
        None,
    )
    if font is None:
        parser.error("specify --font PATH_TO_CJK_FONT")
    mac_bold = Path("/System/Library/Fonts/STHeiti Medium.ttc")
    bold_font = args.bold_font or (mac_bold if args.font is None and mac_bold.is_file() else font)
    config = json.loads((args.results / "config.json").read_text(encoding="utf-8"))
    rows = read_aggregate(args.results / "aggregate.csv")
    args.out.mkdir(parents=True, exist_ok=True)
    plot_slo(rows, config, args.out, font, bold_font)
    plot_windows(rows, config, 80, args.out, font, bold_font)


if __name__ == "__main__":
    main()
