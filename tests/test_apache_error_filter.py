import importlib.util
import io
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location(
    "nault_error_filter",
    Path(__file__).resolve().parents[1] / "scripts" / "apache-error-filter.py",
)
logger = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(logger)


class ApacheErrorFilterTests(unittest.TestCase):
    def test_waf_block_has_no_raw_data(self):
        raw = (b"[security2:error] ModSecurity: Access denied "
               b"SID_SECRET TOKEN_SECRET JSON_SECRET [uri /api/push/subscriptions/SECRET]")
        record = logger.classify(raw)
        self.assertEqual(record, ("security2", "error", "waf_block"))
        result = logger.format_record(record)
        self.assertNotIn("SECRET", result)
        self.assertNotIn("/api/", result)

    def test_waf_warning(self):
        self.assertEqual(logger.classify(b"[security2:error] ModSecurity: Warning. SECRET"),
                         ("security2", "error", "waf_event"))

    def test_allowlist_and_unknown_format(self):
        self.assertEqual(logger.classify(b"[secret:secret] payload"),
                         ("other", "unknown", "apache_event"))
        self.assertEqual(logger.classify(b"raw secret message"),
                         ("other", "unknown", "apache_event"))
        self.assertEqual(logger.classify(b"[proxy_http:error] endpoint secret"),
                         ("proxy_http", "error", "apache_event"))

    def test_non_ascii_input(self):
        self.assertEqual(logger.classify(b"[core:error] \xff\x00 SECRET"),
                         ("core", "error", "apache_event"))

    def test_oversized_line_drained(self):
        raw = (b"x" * (logger.MAX_LINE + 1) +
               b"[security2:error] ModSecurity: Access denied SECRET\n"
               b"[security2:error] ModSecurity: Access denied OTHER\n")
        self.assertEqual(list(logger.records(io.BytesIO(raw))), [
            ("other", "unknown", "apache_event"),
            ("security2", "error", "waf_block"),
        ])

    def test_multiple_lines_never_emit_payload(self):
        raw = b"[ssl:warn] TOKEN\n[proxy:error] SID\nJSON\n"
        records = list(logger.records(io.BytesIO(raw)))
        self.assertEqual(len(records), 3)
        output = "".join(map(logger.format_record, records))
        for marker in ("TOKEN", "SID", "JSON"):
            self.assertNotIn(marker, output)


if __name__ == "__main__":
    unittest.main()
