import os
import unittest

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "doc_cong_to.csv")


class TestData(unittest.TestCase):
    def test_sample_file_is_there(self):
        with open(DATA, encoding="utf-8-sig") as f:
            self.assertTrue(f.readline().startswith("ma_cong_to;"))


if __name__ == "__main__":
    unittest.main()
