"""One-off full corpus comparison; remove before merge."""
import json
import unittest
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter
from unittest.mock import patch
import public_quality as pq

class RoutingMigrationProbe(unittest.TestCase):
    def test_same_corpus_selective_fingerprints(self):
        root=Path(__file__).resolve().parents[1]
        now=datetime.now(timezone.utc)
        rows,_,_,probes=pq.collect(root,now=now)
        with patch("public_quality.location_markets", side_effect=lambda value,*_:pq.legacy_location_markets(value)):
            old,_=pq.build(rows,now,probes)
        new,_=pq.build(rows,now,probes)
        old_by_id={j["id"]:j for j in old}
        new_by_id={j["id"]:j for j in new}
        self.assertEqual(set(old_by_id),set(new_by_id))
        routes=set()
        fingerprints=set()
        duplicate_changes=set()
        transitions=Counter()
        for key,j in new_by_id.items():
            prev=old_by_id[key]
            if prev["location_markets"]!=j["location_markets"]:
                routes.add(key)
                transitions[",".join(prev["location_markets"])+" -> "+",".join(j["location_markets"])]+=1
            if prev["duplicate_review"]!=j["duplicate_review"]:
                duplicate_changes.add(key)
            if prev["content_fingerprint"]!=j["content_fingerprint"]:
                fingerprints.add(key)
        print("ROUTING_MIGRATION",json.dumps(dict(roles=len(new),observations=len(rows),
            changed_routes=len(routes),changed_fingerprints=len(fingerprints),
            stable_fingerprints=len(new)-len(fingerprints),
            duplicate_review_changes=len(duplicate_changes),
            additional_duplicate_changes=len(duplicate_changes-routes),
            unexpected_changes=len(fingerprints-routes-duplicate_changes),
            missed_changes=len((routes|duplicate_changes)-fingerprints),
            transitions=dict(transitions))))
        self.assertGreater(len(new),0)
        self.assertGreater(len(routes),0)
        self.assertEqual(routes|duplicate_changes,fingerprints)
