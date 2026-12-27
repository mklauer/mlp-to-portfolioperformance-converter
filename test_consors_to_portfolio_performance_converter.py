import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch, mock_open

import consors_to_portfolio_performance_converter as cppc

# Synthetic Consors export (no real account data), UTF-8 with BOM. "Łódź"
# is outside cp1252, the Windows default encoding.
SYNTHETIC_CONSORS_EXPORT = (
    "Allgemeine Informationen\r\n"
    "Kontostand;\r\n"
    "Kontoumsätze\r\n"
    "Buchung ;Valuta;Verwendungszweck;Kategorie;Betrag;Währung\r\n"
    "07.08.2026;07.08.2026;Überweisung Größe Müller Łódź;Zubuchung;100,00;EUR\r\n"
    "30.06.2026;30.06.2026;Steuer Rückerstattung;Steuern;-4,16;EUR\r\n"
)


class TestCppc(unittest.TestCase):
    def test_opening_hook_csv(self):
        with patch("builtins.open", mock_open()) as mock_file:
            cppc.opening_hook_csv("test.csv", "r")
            mock_file.assert_called_once_with(
                "test.csv", "r", newline="", encoding="utf-8-sig"
            )

    def test_search_header(self):
        with patch("builtins.print") as mock_print:
            with self.assertRaises(SystemExit):
                cppc.search_header(["test"] * 21)
            mock_print.assert_called_once_with(
                "\033[31mError: Header not found in the first 20 lines\033[0m"
            )

        preamble_and_header = [
            "Konto;Inhaber;Exportdatum",
            "518204736;Erika Mustermann;28.08.2026, 16:07:45",
            "",
            "Allgemeine Informationen",
            "Konto;Inhaber;Exportdatum",
            "518204736;Erika Mustermann;28.08.2026, 16:07:45",
            "Kontostand",
            "Saldo;Währung für Saldo;Datum;max. Verfügungsrahmen;Währung für "
            "max. Verfügungsrahmen",
            "11.200,47;EUR;28.08.2026;26.695,77;EUR",
            "Kontoumsätze",
            "Buchung ;Valuta;Sender / Empfänger;IBAN;BIC;Buchungstext;"
            "Verwendungszweck;Kategorie;Stichwörter;Umsatz geteilt;Betrag;"
            "Währung",
        ]
        header, line_no = cppc.search_header(preamble_and_header)
        self.assertEqual(
            header,
            [
                "Buchung",
                "Valuta",
                "Sender / Empfänger",
                "IBAN",
                "BIC",
                "Buchungstext",
                "Verwendungszweck",
                "Kategorie",
                "Stichwörter",
                "Umsatz geteilt",
                "Betrag",
                "Währung",
            ],
        )
        self.assertEqual(line_no, len(preamble_and_header))

    def test_process_transactions_maps_categories_and_types(self):
        rows = [
            {
                "Buchung": "07.08.2026",
                "Verwendungszweck": "GEMEINSAME GELDANLAGE",
                "Kategorie": "Zubuchung",
                "Betrag": "100,00",
                "Währung": "EUR",
            },
            {
                "Buchung": "30.06.2026",
                "Verwendungszweck": "Steuer",
                "Kategorie": "Steuern",
                "Betrag": "-4,16",
                "Währung": "EUR",
            },
            {
                "Buchung": "19.06.2026",
                "Verwendungszweck": "Umbuchung",
                "Kategorie": "Umbuchung zwischen Konten ",
                "Betrag": "4.000,00",
                "Währung": "EUR",
            },
            {
                "Buchung": "17.10.2025",
                "Verwendungszweck": "U4821936 / Erika Mustermann",
                "Kategorie": "Unkategorisierte Ausgaben",
                "Betrag": "-9.000,00",
                "Währung": "EUR",
            },
        ]

        class FakeWriter:
            def __init__(self):
                self.rows = []

            def writerow(self, row):
                self.rows.append(row)

        writer = FakeWriter()
        row_cnt = cppc.process_transactions(rows, writer, header_offset=11)

        self.assertEqual(row_cnt, 4)
        self.assertEqual(
            [row["Typ"] for row in writer.rows],
            ["Einlage", "Steuern", "Umbuchung (Einlage)", "Entnahme"],
        )
        self.assertEqual(writer.rows[0]["Datum"], "07.08.2026")
        self.assertEqual(writer.rows[0]["Wert"], "100,00")
        self.assertEqual(writer.rows[0]["Buchungswährung"], "EUR")
        self.assertEqual(writer.rows[0]["Notiz"], "GEMEINSAME GELDANLAGE")

    def test_process_transactions_securities_trades(self):
        rows = [
            {
                "Buchung": "29.12.2025",
                "Verwendungszweck": "WP-ABRECHNUNG 0123456789001 Kauf "
                "WKN: A2AQST X(IE)-MSCI WORLD ESG 1C",
                "Kategorie": "Wertpapierkauf",
                "Betrag": "-1.234,56",
                "Währung": "EUR",
            },
            {
                "Buchung": "29.12.2025",
                "Verwendungszweck": "WP-ABRECHNUNG 0123456790001 Verkauf "
                "WKN: A1XB5U X(IE)-MSCI WORLD 1C",
                "Kategorie": "Wertpapierverkauf",
                "Betrag": "1.200,00",
                "Währung": "EUR",
            },
        ]

        class FakeWriter:
            def __init__(self):
                self.rows = []

            def writerow(self, row):
                self.rows.append(row)

        writer = FakeWriter()
        with patch("builtins.print") as mock_print:
            row_cnt = cppc.process_transactions(rows, writer, header_offset=11)
            mock_print.assert_not_called()

        self.assertEqual(row_cnt, 2)
        self.assertEqual([row["Typ"] for row in writer.rows], ["Kauf", "Verkauf"])
        self.assertEqual(writer.rows[0]["WKN"], "A2AQST")
        self.assertEqual(
            writer.rows[0]["Wertpapiername"], "X(IE)-MSCI WORLD ESG 1C"
        )
        self.assertEqual(writer.rows[1]["WKN"], "A1XB5U")
        self.assertEqual(writer.rows[1]["Wertpapiername"], "X(IE)-MSCI WORLD 1C")

    @patch("os.path.exists", return_value=False)
    @patch("builtins.print")
    def test_main_file_not_exists(self, mock_print, mock_exists):
        with patch.object(sys, "argv", ["cppc.py", "input.csv"]):
            with self.assertRaises(SystemExit):
                cppc.main()
            mock_print.assert_called_once_with(
                '\033[31mError: Input file "input.csv" does not exist\033[0m'
            )



class TestCppcEncoding(unittest.TestCase):
    """End-to-end conversion: output must be UTF-8 on every platform."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)

    def test_output_is_utf8_without_bom(self):
        input_path = os.path.join(self.tmpdir, "Umsatzuebersicht.csv")
        output_path = os.path.join(self.tmpdir, "Umsatzuebersicht_pp.csv")
        with open(input_path, "wb") as f:
            f.write(b"\xef\xbb\xbf" + SYNTHETIC_CONSORS_EXPORT.encode("utf-8"))

        argv = ["cppc.py", input_path, "-o", output_path]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            cppc.main()

        with open(output_path, "rb") as f:
            output_bytes = f.read()
        self.assertFalse(output_bytes.startswith(b"\xef\xbb\xbf"))
        text = output_bytes.decode("utf-8")
        self.assertIn("Überweisung Größe Müller Łódź", text)
        self.assertIn("Steuer Rückerstattung", text)
        self.assertIn("Buchungswährung", text)

    def test_missing_header_keeps_existing_output(self):
        input_path = os.path.join(self.tmpdir, "Umsatzuebersicht.csv")
        output_path = os.path.join(self.tmpdir, "Umsatzuebersicht_pp.csv")
        with open(input_path, "wb") as f:
            f.write(b"no header here\r\n" * 25)
        with open(output_path, "wb") as f:
            f.write(b"previous result")
        argv = ["cppc.py", input_path, "-o", output_path]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            with self.assertRaises(SystemExit):
                cppc.main()
        with open(output_path, "rb") as f:
            self.assertEqual(f.read(), b"previous result")

    def test_output_same_as_input_is_refused(self):
        input_path = os.path.join(self.tmpdir, "Umsatzuebersicht.csv")
        data = b"\xef\xbb\xbf" + SYNTHETIC_CONSORS_EXPORT.encode("utf-8")
        with open(input_path, "wb") as f:
            f.write(data)
        argv = ["cppc.py", input_path, "-o", input_path]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            with self.assertRaises(SystemExit):
                cppc.main()
        with open(input_path, "rb") as f:
            self.assertEqual(f.read(), data)


if __name__ == "__main__":
    unittest.main()
