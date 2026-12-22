"""专项手册的档案筛选与处方回填。使用真实条目，离线替代 Milvus 读操作。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.agents import materials
from app.main import app
from app.services.kb import context, exercises, store

RAG = Path(__file__).resolve().parents[2] / "rag"
sys.path.insert(0, str(RAG))
from indexer.exercise import build_meta  # noqa: E402
sys.path.pop(0)


def source_rows():
    for prefix, title in (("LP", "下肢爆发力专项训练手册"), ("BL", "球类专项训练手册")):
        text = (RAG / "supplements" / f"{prefix}.txt").read_text(encoding="utf-8")
        for page, entry in enumerate(text.strip().split("\n\n"), 1):
            heading, body = entry.split("\n", 1)
            meta = build_meta((heading,), body, prefix, set())
            yield dict(doc_title=title, section=heading, chunk_index=page - 1, page_start=page,
                       page_end=page, meta=meta, content=body, stages=meta["fields"]["stages"].split("、"))


class SpecialExercisesTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(store, "info", return_value={"fingerprint": "test"}))
        self.enterContext(patch.object(store, "query", return_value=list(source_rows())))
        self.enterContext(patch.object(exercises, "_cache", None))
        self.env = dict(supervision="体育教师", space="较大", equipment=["篮球", "足球", "标志线", "高度标志物", "标志碟"])
        self.enterContext(patch.object(exercises.settings, "kb_equipment", self.env["equipment"]))

    def codes(self, stage="初中", **changes):
        return {ex.code for ex in exercises.candidates(stage, {**self.env, **changes})}

    def test_catalog_and_details(self):
        with TestClient(app) as client:
            result = client.get("/api/v1/exercises").json()
            self.assertEqual(result["count"], 14)
            for item in result["exercises"]:
                self.assertEqual(item["group"], "单人")
                for key in ("purpose", "focus", "stages", "requirements", "start", "steps", "tips",
                            "safety", "variants", "dosage_hint", "source"):
                    self.assertTrue(item[key], (key, item["id"]))
                self.assertEqual(client.get("/api/v1/exercises/" + item["id"]).json(), item)
        self.assertEqual(exercises.catalog()["LP008"].category, "平衡")

    def test_candidates(self):
        self.assertEqual(len(self.codes()), 14)
        self.assertEqual(self.codes("小学低年级"), {"LP001", "LP004", "LP006", "LP008", "BL001", "BL004", "BL005"})
        self.assertNotIn("LP007", self.codes("小学高年级"))
        self.assertFalse(self.codes(None))
        self.assertFalse(self.codes(supervision="无人"))
        self.assertEqual(self.codes(supervision="家长陪同"), {"BL001", "BL004", "BL005"})
        self.assertEqual(self.codes(equipment=["球"]), {"LP001", "LP002", "LP004", "LP005", "LP007", "LP008"})
        self.assertEqual({c for c in self.codes(equipment=["篮球"]) if c.startswith("BL")}, {"BL001", "BL002", "BL003"})
        self.assertEqual({c for c in self.codes(equipment=["足球"]) if c.startswith("BL")}, {"BL004", "BL005"})
        self.assertFalse(self.codes(space="较小") & {"LP004", "LP005", "LP007", "BL002", "BL003", "BL006"})

    def test_prescription_context(self):
        assessment = context.standards.Assessment(sex="女", grade="初一", grade_inferred=False)
        with patch.object(context.standards, "assess", return_value=assessment), patch.object(context.ev, "retrieve", return_value=[]):
            ctx = context.build({"training_environment": {**self.env, "equipment": ["篮球"]}})
        block = materials.catalog_block(ctx)
        self.assertIn("[LP004] 立定跳远", block)
        self.assertIn("[BL002] 行进间变向运球", block)
        self.assertNotIn("[BL004]", block)
        self.assertIn("示例用量", block)
