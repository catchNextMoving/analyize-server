"""Read the label inside a selected Korean mobile timeframe button."""

import re


def read_outlined_timeframe(image, records, recognize):
    import cv2
    import numpy as np

    height, width = image.shape[:2]
    row_positions = [
        float(np.mean(np.asarray(box)[:, 1]))
        for box, text, _ in records
        if re.fullmatch(r"[틱초분일주월년 ]{1,8}", text.strip())
        and height * 0.15 < box[0][1] < height * 0.40
    ]
    if not row_positions:
        return records
    center = round(float(np.median(row_positions)))
    radius = round(width * 0.10)
    top = max(0, center - radius)
    strip = image[top : center + radius]
    background = np.median(strip[center - top], axis=0)
    edges = (np.max(np.abs(strip.astype(float) - background), axis=2) > 55).astype(
        np.uint8
    )
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes, crops = [], []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if abs(y + h / 2 - (center - top)) > width * 0.02:
            continue
        if not (
            0.034 * width < h < 0.13 * width
            and 0.65 * h < w < 2.1 * h
            and width * 0.28 < x < width * 0.82
        ):
            continue
        if cv2.contourArea(contour) < 0.85 * (w - 1) * (h - 1):
            continue
        if min(w, h) < 12 or any(abs(x - old[0]) < 0.01 * width for old in boxes):
            continue
        boxes.append((x, y + top, w, h))
        inset = max(2, round(min(w, h) * 0.05))
        crop = strip[y + inset : y + h - inset, x + inset : x + w - inset]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if np.median(gray) < 120:
            gray = 255 - np.max(crop, axis=2)
        gray = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
        crops.append(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))
    if not 1 <= len(crops) <= 5:
        return records
    result = recognize(crops)
    selected = [
        (box, text, score)
        for box, text, score in zip(boxes, result.txts, result.scores, strict=True)
        if score >= 0.90
        and re.fullmatch(r"(?:[틱초분일주월년]|\d{1,3}(?:분|시간)?)", text)
    ]
    if len(selected) != 1:
        return records
    (x, y, w, h), text, score = selected[0]
    if text.isdigit():
        text += "분"
    # Other labels in this toolbar are available choices, not selected intervals.
    other_rows = [
        r
        for r in records
        if abs(float(np.mean(np.asarray(r[0])[:, 1])) - center) > h * 0.5
    ]
    return [
        *other_rows,
        ([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], text, score),
    ]
