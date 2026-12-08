#!/usr/bin/env python3
"""
Tests for motion signature person references.

Use signature-who-integrity-diagnostics.py for more detailed diagnostics output file.
"""

import re, os
import unittest
import tqdm
from pathlib import Path

import polars as pl
from pyriksdagen.io import parse_tei
from pyriksdagen.utils import corpus_iterator, infer_metadata
from trainerlog import get_logger
from pyriksdagen.utils import XML_NS, TEI_NS

LOGGER = get_logger(name="signature-who-integrity")

# Current values; not to be exceeded
ACCEPTED_SIGNATURE_WHO_FAILURES = 5
ACCEPTED_DUPLICATE_MAPPED_SIGNERS = 2117
ACCEPTED_UNSUPPORTED_SIGNATURE_LOCATIONS = 600

PERSONS_ROOT = Path(os.environ.get("PERSONS_ROOT", "../riksdagen-persons"))

class SignatureWhoIntegrityTests(unittest.TestCase):

    def test_missing_whos(self):
        """The number of missing ``@who`` attributes should not exceed the current number"""
        persons = pl.read_csv(PERSONS_ROOT / "data" / "person.csv")
        person_ids = set(persons.get_column("person_id"))

        failures = 0
        for path in tqdm.tqdm(sorted(corpus_iterator("motions", corpus_root="data"))):
            root, ns = parse_tei(path)
            for signatureBlock in root.findall(f".//{TEI_NS}signatureBlock"):
                for item in signatureBlock.findall(f".//{TEI_NS}item"):
                    if item.get("type") == "signature":
                        person_id = item.get("who")
                        if person_id is None:
                            LOGGER.error(f"No who attribute in {path}, signature: {item.text}")
                            failures += 1
                        elif person_id != "unknown" and person_id not in person_ids:
                            LOGGER.error(f"who attribute {person_id} in {path} is not in the persons database")
                            failures += 1


        self.assertLessEqual(
            failures,
            ACCEPTED_SIGNATURE_WHO_FAILURES,
            (
                f"{failures} invalid signature @who reference(s), exceeding "
                f"current-data baseline {ACCEPTED_SIGNATURE_WHO_FAILURES}; "
            ),
        )

    def test_location_specifiers(self):
        """Check that the location specifiers in the signatures match the database."""
        
        locations = pl.read_csv(
            PERSONS_ROOT / "data" / "location_specifier.csv",
            infer_schema_length=10000
        )
        location_dict, all_locations = {}, set()
        for person_id, location in locations.iter_rows():
            location_dict[person_id] = location_dict.get(person_id, set()).union({location})
            all_locations.add(location)

        location_expression = re.compile(r"i ([A-ZÅÄÖ][a-zåöä]{2,18})")
        failures = 0

        # Skip 2000 -> due to generally missing most i-orts
        for path in tqdm.tqdm(list(corpus_iterator("motions", start=1867, end=1999, corpus_root="data"))):
            root, ns = parse_tei(path)
            for signatureBlock in root.findall(f".//{TEI_NS}signatureBlock"):
                person_ids = set()
                locations = set()
                no_of_signatures = 0
                for item in signatureBlock.findall(f".//{TEI_NS}item"):
                    person_id = item.get("who", "unknown")
                    if person_id != "unknown":
                        person_ids.add(person_id)

                    m = location_expression.search(" ".join(item.text.split()))
                    if m is not None:
                        iort = m.group(1)
                        if iort in all_locations:
                            locations.add(iort)

                    m = location_expression.match(" ".join(item.text.split()).replace(".", ""))
                    if m is None:
                        if item.get("type") == "signature":
                            no_of_signatures += 1

                db_locations = set()
                for person_id in person_ids:
                    db_locations = db_locations.union(location_dict.get(person_id, {}))

                setdiff = locations - db_locations
                # Only raise error if it seems that all signatures are mapped
                if len(setdiff) >= 1 and len(person_ids) >= 1 and len(person_ids) >= no_of_signatures:
                    msg = f"In {path}, signature block with people {person_ids} inconsistent i-ort(s): {locations - db_locations}"
                    LOGGER.error(msg)
                    failures += len(setdiff)
            
        self.assertLessEqual(
            failures,
            ACCEPTED_UNSUPPORTED_SIGNATURE_LOCATIONS,
            (
                f"{failures} inconsistent location specifier(s), exceeding "
                f"current-data baseline {ACCEPTED_UNSUPPORTED_SIGNATURE_LOCATIONS}; "
            ),
        )


    def test_duplicates(self):
        """Test that there are not too many duplicated signers in each signature block."""
        failures = 0
        for path in tqdm.tqdm(list(corpus_iterator("motions", corpus_root="data"))):
            root, ns = parse_tei(path)
            for signatureBlock in root.findall(f".//{TEI_NS}signatureBlock"):
                whos = set()
                for item in signatureBlock.findall(f".//{TEI_NS}item"):
                    if item.get("who", "unknown") != "unknown":
                        who = item.get("who")
                        if who in whos:
                            LOGGER.error(f"Duplicated who attribute in {path}, signature: {who}")
                            failures += 1
                        else:
                            whos.add(who)


        self.assertLessEqual(
            failures,
            ACCEPTED_DUPLICATE_MAPPED_SIGNERS,
            (
                f"{failures} duplicate mapped signer(s), exceeding current-data "
                f"baseline {ACCEPTED_DUPLICATE_MAPPED_SIGNERS}"
            ),
        )

if __name__ == "__main__":
    unittest.main()
