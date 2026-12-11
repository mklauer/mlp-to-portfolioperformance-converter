import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch, mock_open

import common
import mlp_to_portfolio_performance_converter as mppc

# Synthetic MLP export (no real account data). Umlauts in Buchungstext and
# Verwendungszweck must survive the conversion regardless of input encoding.
SYNTHETIC_MLP_EXPORT = (
    "Umsätze Vermögensdepot Konto;\r\n"
    "Zeitraum;01.01.2026 - 31.01.2026\r\n"
    "\r\n"
    "Buchungstag;Valuta;Buchungstext;Verwendungszweck;Kundenreferenz;Betrag\r\n"
    "02.01.2026;02.01.2026;Gutschrift;Überweisung Größe Müller ÄÖÜ äöü ß;;100.00\r\n"
    "03.01.2026;03.01.2026;Lastschrift;Rückbuchung Gebühr Prüfung;;-5.50\r\n"
)


class TestMppc(unittest.TestCase):
    def test_opening_hook_csv(self):
        with patch("common.detect_encoding", return_value="iso-8859-1"):
            with patch("builtins.open", mock_open()) as mock_file:
                mppc.opening_hook_csv("test.csv", "r")
                mock_file.assert_called_once_with(
                    "test.csv", "r", newline="", encoding="iso-8859-1"
                )

    def test_print_message(self):
        with patch("builtins.print") as mock_print:
            mppc.print_message("test", 31)
            mock_print.assert_called_once_with("\033[31mtest\033[0m")

    def test_convert_to_german_number(self):
        self.assertEqual(mppc.convert_to_german_number("1,000.00"), "1.000,00")
        self.assertEqual(mppc.convert_to_german_number("1000.00"), "1.000,00")
        self.assertEqual(mppc.convert_to_german_number("600,00"), "600,00")
        self.assertEqual(mppc.convert_to_german_number("-600.00"), "-600,00")
        self.assertEqual(mppc.convert_to_german_number("-99.87"), "-99,87")

    def test_is_string_of_positive_number(self):
        self.assertTrue(mppc.is_positive("1.000,00"))
        self.assertTrue(mppc.is_positive("1.000"))
        self.assertTrue(mppc.is_positive("1.000,-"))
        self.assertFalse(mppc.is_positive("-99,99"))
        self.assertFalse(mppc.is_positive("  -99,99"))

    def test_search_header(self):
        with patch("builtins.print") as mock_print:
            with self.assertRaises(SystemExit):
                mppc.search_header(["test"] * 21)
            mock_print.assert_called_once_with(
                "\033[31mError: Header not found in the first 20 lines\033[0m"
            )

        header, line_no = mppc.search_header(["Buchungstag;Betrag"])
        self.assertEqual(header, ["Buchungstag", "Betrag"])
        self.assertEqual(line_no, 1)

        header, line_no = mppc.search_header(["test"] * 2 + ["Buchungstag;Betrag"])
        self.assertEqual(header, ["Buchungstag", "Betrag"])
        self.assertEqual(line_no, 3)

    @patch("os.path.exists", return_value=False)
    @patch("builtins.print")
    def test_main_file_not_exists(self, mock_print, mock_exists):
        with patch.object(sys, "argv", ["mlpc.py", "input.csv"]):
            with self.assertRaises(SystemExit):
                mppc.main()
            mock_print.assert_called_once_with(
                '\033[31mError: Input file "input.csv" does not exist\033[0m'
            )


class TestMppcEncoding(unittest.TestCase):
    """End-to-end conversion of synthetic exports in both MLP encodings."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)

    def _write_input(self, data):
        path = os.path.join(self.tmpdir, "Umsaetze.csv")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _convert(self, input_path):
        output_path = os.path.join(self.tmpdir, "Umsaetze_pp.csv")
        argv = ["mlpc.py", input_path, "-o", output_path]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            mppc.main()
        with open(output_path, "rb") as f:
            return f.read()

    def _assert_umlauts_survive(self, output_bytes):
        # Must be valid UTF-8 (no BOM) independent of the platform default
        # encoding (cp1252 on Windows).
        self.assertFalse(output_bytes.startswith(b"\xef\xbb\xbf"))
        text = output_bytes.decode("utf-8")
        self.assertIn("Überweisung Größe Müller ÄÖÜ äöü ß", text)
        self.assertIn("Rückbuchung Gebühr Prüfung", text)
        self.assertIn("Buchungswährung", text)
        self.assertNotIn("Ã", text)

    def test_detect_encoding(self):
        cases = {
            b"\xef\xbb\xbf" + "Ä".encode("utf-8"): "utf-8-sig",
            "Ä".encode("utf-8"): "utf-8-sig",
            b"plain ascii": "utf-8-sig",
            "Ä€„“–".encode("cp1252"): "cp1252",
            # 0x81 is undefined in cp1252: last resort is iso-8859-1
            b"\x81\xc4": "iso-8859-1",
        }
        for data, expected in cases.items():
            with self.subTest(data=data):
                self.assertEqual(common.detect_encoding(self._write_input(data)), expected)

    def test_utf8_bom_input(self):
        data = b"\xef\xbb\xbf" + SYNTHETIC_MLP_EXPORT.encode("utf-8")
        self._assert_umlauts_survive(self._convert(self._write_input(data)))

    def test_iso_8859_1_input(self):
        data = SYNTHETIC_MLP_EXPORT.encode("iso-8859-1")
        self._assert_umlauts_survive(self._convert(self._write_input(data)))

    def test_cp1252_input_keeps_euro_sign(self):
        data = SYNTHETIC_MLP_EXPORT.replace("Gebühr", "Gebühr 5 €").encode("cp1252")
        text = self._convert(self._write_input(data)).decode("utf-8")
        self.assertIn("Rückbuchung Gebühr 5 € Prüfung", text)

    def test_missing_header_keeps_existing_output(self):
        input_path = self._write_input(b"no header here\r\n" * 25)
        output_path = os.path.join(self.tmpdir, "Umsaetze_pp.csv")
        with open(output_path, "wb") as f:
            f.write(b"previous result")
        argv = ["mlpc.py", input_path, "-o", output_path]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            with self.assertRaises(SystemExit):
                mppc.main()
        with open(output_path, "rb") as f:
            self.assertEqual(f.read(), b"previous result")

    def test_output_same_as_input_is_refused(self):
        data = b"\xef\xbb\xbf" + SYNTHETIC_MLP_EXPORT.encode("utf-8")
        input_path = self._write_input(data)
        argv = ["mlpc.py", input_path, "-o", input_path]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            with self.assertRaises(SystemExit):
                mppc.main()
        with open(input_path, "rb") as f:
            self.assertEqual(f.read(), data)


if __name__ == "__main__":
    unittest.main()
