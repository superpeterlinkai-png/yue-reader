import math
import unittest
from unittest.mock import patch

import standalone_ocr


class OCRGeometryTests(unittest.TestCase):
    def test_normalizes_and_clamps_visible_page_coordinates(self):
        result = standalone_ocr.normalize_result(
            [[[-2, 10], [98, 10], [98, 30], [-2, 30]]], ["Hello"], [0.93], 200, 100)
        self.assertEqual(result["words"][0]["bbox"], [0, 0.1, 0.49, 0.19999999999999998])
        self.assertEqual(result["text"], "Hello")
        self.assertEqual((result["width"], result["height"]), (200, 100))

    def test_facing_page_reading_order(self):
        boxes, texts = [], []
        for row in range(6):
            for side, start in [("Left", 30), ("Right", 570)]:
                boxes.append([[start, 100 + row * 50], [start + 350, 100 + row * 50],
                              [start + 350, 120 + row * 50], [start, 120 + row * 50]])
                texts.append(f"{side} {row}")
        result = standalone_ocr.normalize_result(boxes, texts, [0.9] * len(texts), 1000, 800)
        self.assertEqual(result["text"].splitlines(), [f"Left {i}" for i in range(6)] + [f"Right {i}" for i in range(6)])

    def test_bad_or_empty_boxes_are_not_saved(self):
        result = standalone_ocr.normalize_result(
            [[[math.nan, 0], [10, 0], [10, 5], [0, 5]], [[300, 0], [310, 0], [310, 5], [300, 5]]],
            ["bad", "outside"], [0.9, 0.8], 100, 100)
        self.assertEqual(result["words"], [])
        self.assertEqual(standalone_ocr.normalize_result(None, None, None, 100, 100)["text"], "")

    def test_runtime_api_rejects_remote_url(self):
        with self.assertRaises(ValueError):
            standalone_ocr.ocr_image("https://example.com/page.png")

    def test_missing_models_report_unavailable(self):
        with patch("standalone_ocr.model_paths", side_effect=RuntimeError("missing")):
            self.assertFalse(standalone_ocr.is_available())


if __name__ == "__main__":
    unittest.main()
