"""Regression checks for the signature estimator using temporary motion fixtures."""

from importlib import import_module
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lxml import etree
import polars as pl


estimator = import_module("quality.qe_signature-matching")


class TestSignatureMatching(unittest.TestCase):
    def setUp(self):
        self.root = Path("test/data")

    def motion(self, number, body_ids, metadata_ids):
        """Write a source fixture whose body and header can disagree."""
        path = Path(".") / f"mot-1901--ak--{number:05}.xml"
        destination = self.root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        persons = "".join(f"<person><idno>{pid}</idno></person>" for pid in metadata_ids)
        signatures = "".join(f'<item type="signature" who="{pid}"/>' for pid in body_ids)
        with destination.open("w") as f:
            f.write(
            '<TEI xmlns="http://www.tei-c.org/ns/1.0">'
            f"<teiHeader><profileDesc><particDesc><listPerson>{persons}</listPerson>"
            "</particDesc></profileDesc></teiHeader>"
            f"<text><body><signatureBlock><list>{signatures}</list></signatureBlock></body></text></TEI>"
            )
        return destination

    def test_unreadable_xml_stops_estimation(self):
        """An unreadable motion cannot become an empty prediction."""
        malformed = self.root / "malformed.xml"
        malformed.write_text("<TEI>", encoding="utf-8")
        with self.assertRaises(etree.XMLSyntaxError):
            estimator.xml_signees(malformed)
        with self.assertRaises(OSError):
            estimator.xml_signees(self.root / "missing.xml")

    def test_correct_signatures_found(self):
        """An unreadable motion cannot become an empty prediction."""
        all_ids = ["i-123456", "i-abcdef"]

        motion = self.motion(123456, all_ids, all_ids)
        found_signees = estimator.xml_signees(motion)["body_ids"][0]
        self.assertEqual(set(all_ids), set(found_signees), f"Written and found IDs differ: {all_ids} {found_signees}")


if __name__ == "__main__":
    unittest.main()
