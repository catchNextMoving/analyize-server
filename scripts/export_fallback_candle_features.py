from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
from PIL import Image, ImageDraw, ImageFont

from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.contracts.search import DateRange
from app.shared.enums import CandleInterval


def main() -> None:
    out_dir = Path("testImg")
    out_dir.mkdir(exist_ok=True)
    image_paths = [
        ("testImg1", Path("testImg/testImg1.jpg")),
        ("testImg100kb", Path("testImg/testImg100kb.jpg")),
        ("testImg200kb", Path("testImg/testImg200kb.jpg")),
    ]
    metadata = ExtractedChartMetadata(
        symbol="GUAUSDT",
        interval=CandleInterval.ONE_DAY,
        date_range=DateRange(
            start_time=datetime(2026, 4, 12, 9, tzinfo=ZoneInfo("Asia/Seoul")),
            end_time=datetime(2026, 6, 21, 9, tzinfo=ZoneInfo("Asia/Seoul")),
        ),
        warnings=[],
    )
    extractor = ImageShapeExtractor()
    results = {}
    for name, path in image_paths:
        image = cv2.imread(str(path))
        result = extractor.extract_shape_points(metadata, path.read_bytes(), 48)
        results[name] = {
            "path": path,
            "bytes": path.stat().st_size,
            "resolution": None if image is None else (image.shape[1], image.shape[0]),
            "result": result,
        }

    graph_paths = _write_price_graphs(out_dir, results)
    print({"graphs": [str(path) for path in graph_paths]})


def _write_price_graphs(out_dir: Path, results) -> list[Path]:
    paths: list[Path] = []
    for name, data in results.items():
        image = _draw_line_graph(
            title=f"{name} price_level by candle index",
            series={name: data},
            value_getter=lambda point: point.price_level,
            y_min=0.0,
            y_max=1.0,
            width=1200,
            height=700,
        )
        path = out_dir / f"fallback_price_level_{name}.png"
        image.save(path)
        paths.append(path)
    return paths


def _draw_line_graph(
    title: str,
    series,
    value_getter,
    y_min: float,
    y_max: float,
    width: int,
    height: int,
) -> Image.Image:
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    margin_left = 90
    margin_right = 40
    margin_top = 70
    margin_bottom = 80
    plot_width = width - margin_left - margin_right
    plot_height = height - margin_top - margin_bottom
    colors = {
        "testImg1": (24, 93, 185),
        "testImg100kb": (220, 118, 21),
        "testImg200kb": (34, 139, 74),
    }

    draw.text((margin_left, 24), title, fill=(0, 0, 0), font=font)
    draw.rectangle(
        [margin_left, margin_top, margin_left + plot_width, margin_top + plot_height],
        outline=(20, 20, 20),
    )

    for grid_index in range(6):
        ratio = grid_index / 5
        y = margin_top + int(plot_height * ratio)
        value = y_max - ((y_max - y_min) * ratio)
        draw.line(
            [(margin_left, y), (margin_left + plot_width, y)], fill=(225, 225, 225)
        )
        draw.text((10, y - 6), f"{value:.2f}", fill=(80, 80, 80), font=font)

    for tick in range(0, 48, 8):
        x = margin_left + int(plot_width * (tick / 47))
        draw.line(
            [(x, margin_top + plot_height), (x, margin_top + plot_height + 5)],
            fill=(20, 20, 20),
        )
        draw.text(
            (x - 8, margin_top + plot_height + 12),
            str(tick),
            fill=(80, 80, 80),
            font=font,
        )

    draw.text(
        (margin_left + plot_width // 2 - 45, height - 35),
        "candle index",
        fill=(0, 0, 0),
        font=font,
    )
    draw.text((12, margin_top - 30), "price_level", fill=(0, 0, 0), font=font)

    legend_x = margin_left + plot_width - 230
    legend_y = 24
    for offset, name in enumerate(series):
        color = colors.get(name, (0, 0, 0))
        y = legend_y + (offset * 18)
        draw.line([(legend_x, y + 6), (legend_x + 28, y + 6)], fill=color, width=3)
        draw.text((legend_x + 36, y), name, fill=(0, 0, 0), font=font)

    for name, data in series.items():
        points = data["result"].points
        if not points:
            continue
        color = colors.get(name, (0, 0, 0))
        xy_points = []
        for index, point in enumerate(points):
            x = margin_left + int(plot_width * (index / max(1, len(points) - 1)))
            value = value_getter(point)
            clipped = max(y_min, min(y_max, value))
            y_ratio = (clipped - y_min) / max(0.000001, y_max - y_min)
            y = margin_top + plot_height - int(plot_height * y_ratio)
            xy_points.append((x, y))
        if len(xy_points) > 1:
            draw.line(xy_points, fill=color, width=3)
        for x, y in xy_points:
            draw.ellipse([x - 2, y - 2, x + 2, y + 2], fill=color)

    return image


if __name__ == "__main__":
    main()
