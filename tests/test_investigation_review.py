"""Exercise review checkpoints and evidence provenance against a disposable case."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from modules import event_store as store
from modules import investigation_review as review
from routes.review import review_api
from routes.timeline import timeline_api


class InvestigationReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for attr, value in (("PROJECT_ROOT", root), ("DATABASE_PATH", root / "case.db")):
            self.enterContext(patch.object(store, attr, value))
        store.initialize_database()
        with store.connect_db() as db:
            for name in ("alpha", "beta"):
                db.execute("INSERT INTO evidence VALUES (?, ?, ?, 'hash', 1, 'today')", (name, name, name))
        app = Flask(__name__)
        app.register_blueprint(review_api)
        app.register_blueprint(timeline_api)
        self.client = app.test_client()

    def event(self, evidence, event_type, timestamp, **raw):
        with store.connect_db() as db:
            return db.execute("""INSERT INTO events
                (evidence_id,event_type,original_timestamp,description,raw_event_json,event_hash)
                VALUES (?, ?, ?, ?, ?, ?)""", (evidence, event_type, timestamp, event_type,
                json.dumps(raw), str(timestamp))).lastrowid

    def test_incremental_rules_and_scoped_breadcrumbs(self):
        before = self.event("alpha", "fs:stat", 0)
        anchor = self.event("alpha", "windows:evt:record", 10, event_identifier=517, source_name="Security")
        self.event("beta", "fs:stat", 11)
        after = self.event("alpha", "fs:stat", 20)
        self.assertTrue(review.scan_rules())
        self.assertFalse(review.scan_rules())
        data = self.client.get(f"/api/investigation-review?event={anchor}").get_json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["markers"][0]["priority"], "critical")
        self.assertEqual([e["id"] for e in data["leads"][0]["events"]], [before, anchor, after])
        self.event("beta", "windows:registry:usb", -15)
        self.assertTrue(review.scan_rules())
        store.delete_evidence("alpha")
        data = self.client.get("/api/investigation-review").get_json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["leads"][0]["events"][0]["filename"], "beta")

    def test_validated_model_output_and_checkpoint(self):
        first = self.event("alpha", "x", 1)
        anchor = self.event("alpha", "y", 2)
        other = self.event("beta", "z", 3)
        lead = {"anchor_id": anchor, "event_ids": [anchor, first], "priority": "critical",
                "title": "Audit record changed", "observation": "Two records share an account.",
                "hypothesis": "They may be linked.", "next_check": "Compare the account IDs."}
        with patch.object(review, "structured_reply", return_value={"leads": [lead]}) as call:
            self.assertTrue(review.review_model_window("test", "Test model"))
            contexts = json.loads(call.call_args.args[1][1]["content"])
            self.assertEqual({e["id"] for e in contexts}, {first, anchor})
            # A reply that cites events from the previous source cannot be saved.
            self.assertTrue(review.review_model_window("test", "Test model"))
            self.assertFalse(review.review_model_window("test", "Test model"))
        data = self.client.get(f"/api/investigation-review?event={other}&anchor={anchor}").get_json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["markers"], [])
        self.assertEqual(data["skipped_batches"], 1)
        self.assertEqual(data["leads"][0]["origin"], "Test model")
        self.assertEqual([e["id"] for e in data["leads"][0]["events"]], [first, anchor])

    def test_failure_and_deletion_during_inference(self):
        anchor = self.event("alpha", "x", 1)
        with patch.object(review, "structured_reply", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                review.review_model_window("test", "Test model")
        with store.connect_db() as db:
            self.assertEqual(db.execute("SELECT last_id FROM review_progress WHERE reviewer='model'").fetchone()[0], 0)

        def delete_during_request(*args):
            store.delete_evidence("alpha")
            return {"leads": [{"anchor_id": anchor, "event_ids": [anchor], "priority": "review",
                               "title": "A", "observation": "B", "hypothesis": "C", "next_check": "D"}]}
        with patch.object(review, "structured_reply", side_effect=delete_during_request):
            self.assertTrue(review.review_model_window("test", "Test model"))
        self.assertEqual(self.client.get("/api/investigation-review").get_json()["total"], 0)

    def test_breadcrumb_locates_event_within_filtered_timeline(self):
        first = self.event("alpha", "x", 1)
        anchor = self.event("alpha", "x", 2)
        self.event("alpha", "x", 3)
        self.event("beta", "x", 0)
        with store.connect_db() as db:
            db.execute("UPDATE events SET original_timestamp=2 WHERE id=?", (first,))
        prefix = f"/api/timeline?limit=1&evidence_id=alpha&locate={anchor}"
        for query in ("", "&order=newest", "&q=x"):
            data = self.client.get(prefix + query).get_json()
            self.assertEqual(data["events"][0]["id"], anchor)
            self.assertEqual(data["page"], 2)
        with store.connect_db() as db:
            db.execute("UPDATE events SET original_timestamp=NULL WHERE id=?", (anchor,))
        data = self.client.get(prefix).get_json()
        self.assertEqual(data["events"][0]["id"], anchor)
        self.assertEqual(data["page"], 3)

    def test_cloud_automatic_review_requires_explicit_configuration(self):
        with patch.dict("os.environ", {"AI_PROVIDER": "openai", "AI_AUTO_OPENAI": ""}):
            self.assertIsNone(review.automatic_model()[0])
        self.assertEqual(self.client.get("/api/investigation-review?event=-1").status_code, 400)
