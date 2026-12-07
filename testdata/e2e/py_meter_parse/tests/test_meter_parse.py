import unittest

from meter_parse import average, parse_reading, total_by_meter


class TestMeterParse(unittest.TestCase):
    def test_parse_ok(self):
        self.assertEqual(parse_reading("CT-0001;2026-11-03T04:15;1234.5"),
                         {"meter": "CT-0001", "time": "2026-11-03T04:15", "kwh": 1234.5})

    def test_bad_format(self):
        self.assertIsNone(parse_reading("CT-0001;2026-11-03T04:15"))
        self.assertIsNone(parse_reading("CT-0001;2026-11-03T04:15;abc"))

    def test_negative(self):
        self.assertIsNone(parse_reading("CT-0001;2026-11-03T04:15;-3"))

    def test_average(self):
        self.assertEqual(average([1.0, 2.0, 3.0]), 2.0)

    def test_total_by_meter(self):
        lines = ["CT-1;t1;1.5", "CT-2;t1;2", "CT-1;t2;2.5", "rác"]
        self.assertEqual(total_by_meter(lines), {"CT-1": 4.0, "CT-2": 2.0})


if __name__ == "__main__":
    unittest.main()
