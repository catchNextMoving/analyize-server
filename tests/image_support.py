"""Real, deterministic chart pixels for HTTP and pipeline tests."""

import cv2
import numpy as np


def candle_image(*, light=False, monochrome=False, hollow=False, count=24):
    image = np.full((420, 760, 3), 245 if light else 18, np.uint8)
    for i in range(count):
        x = 85 + i * (570 // max(count, 1))
        y = 265 - i * 4
        color = (
            ((30, 30, 30) if light else (220, 220, 220))
            if monochrome
            else ((80, 210, 80) if i % 2 == 0 else (70, 70, 220))
        )
        cv2.line(image, (x, y - 14), (x, y + 32), color, 1)
        cv2.rectangle(image, (x - 4, y), (x + 4, y + 18), color, 1 if hollow else -1)
    return image


def encode_image(image, extension=".png"):
    ok, data = cv2.imencode(extension, image)
    assert ok
    return data.tobytes()


def labeled_candle_image():
    image = candle_image()
    cv2.putText(
        image, "BTC/USDT", (28, 46), cv2.FONT_HERSHEY_SIMPLEX, 1, (240, 240, 240), 2
    )
    cv2.putText(image, "1h", (30, 105), cv2.FONT_HERSHEY_SIMPLEX, 1, (240, 240, 240), 2)
    return image


CANDLE_PNG = encode_image(labeled_candle_image())
