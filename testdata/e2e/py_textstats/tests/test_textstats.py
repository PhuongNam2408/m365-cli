import unittest

from textstats import char_freq, longest_word, normalize, word_count


class TestTextStats(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("  Xin   chào\tthế giới \n"), "Xin chào thế giới")

    def test_word_count(self):
        self.assertEqual(word_count("Công tơ điện tử ba pha"), 6)
        self.assertEqual(word_count(""), 0)
        self.assertEqual(word_count("   "), 0)

    def test_char_freq(self):
        self.assertEqual(char_freq("Aa b"), {"a": 2, "b": 1})

    def test_longest_word(self):
        self.assertEqual(longest_word("đo đếm điện năng"), "điện")
        self.assertEqual(longest_word(""), "")


if __name__ == "__main__":
    unittest.main()
