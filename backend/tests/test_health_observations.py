import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.agents import designer, materials, planner, progression, reviewer, summary
from app.main import app
from app.prompts import profile as profile_prompt
from app.schemas.record import HealthRecord
from app.services import data_loader, profile_grading, profile_service
from app.services.health_observations import OBSERVATION_FIELDS, observation_block
from app.services.kb.context import health_conditions


class HealthObservationTests(unittest.TestCase):
    def setUp(self):
        self.exam = dict(ZYSL="4.6", YYSL="4.8", ZYJSL="1.0", YYJSL="", JZ="疑似侧弯，待进一步检查")
        self.record = HealthRecord(name="测试档案", physical_exam=self.exam)

    def test_save_and_read_preserves_five_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "students.json"
            path.write_text(json.dumps({"students": []}))
            with patch.object(data_loader, "STUDENTS_FILE", path):
                data_loader.all_students.cache_clear()
                try:
                    with TestClient(app) as client:
                        saved = client.post("/api/v1/students", json=self.record.model_dump())
                        self.assertEqual(saved.status_code, 200)
                        loaded = client.get("/api/v1/students/" + saved.json()["student_id"]).json()
                        for key, value in self.exam.items():
                            self.assertEqual(loaded["physical_exam"][key], value)
                finally:
                    data_loader.all_students.cache_clear()

    def test_profile_assembly_preserves_observations(self):
        grading = profile_grading.offline(self.record.to_prompt_dict())
        result = profile_service._assemble({}, record=self.record, grading=grading)
        for name, key, _label in OBSERVATION_FIELDS:
            self.assertEqual(getattr(result.basic, name), self.exam[key])
        self.assertIsNone(result.overall.score)

    def test_empty_fields_are_not_normalized_to_normal(self):
        record = HealthRecord()
        grading = profile_grading.offline(record.to_prompt_dict())
        result = profile_service._assemble({}, record=record, grading=grading)
        self.assertTrue(all(getattr(result.basic, name) == "" for name, _key, _label in OBSERVATION_FIELDS))
        self.assertEqual(health_conditions({}), [])
        self.assertEqual(health_conditions({"physical_exam": {"JZ": "正常"}}), [])
        self.assertIn("右眼近视力：未提供", observation_block(self.record.to_prompt_dict()))

    def test_raw_vision_is_considered_without_evaluation(self):
        conditions = health_conditions(self.record.to_prompt_dict())
        self.assertTrue(any(self.exam["JZ"] in line for line in conditions))
        self.assertTrue(any("左眼视力4.6" in line for line in conditions))
        self.assertFalse(any("近视度数" in line for line in conditions))

    def test_all_agents_receive_rules_and_record_fields(self):
        for agent in (planner, designer, reviewer, progression, summary):
            self.assertIn("不把近视力当成近视度数", agent.AGENT.system)
        view = self.record.to_prompt_dict()
        for _name, key, label in OBSERVATION_FIELDS:
            self.assertIn(key, materials.record_block(view))
            self.assertIn(label, materials.record_block(view))
        with patch.object(materials, "knowledge", return_value=""), patch.object(materials, "student_line", return_value=""):
            frame = {"week": 2, "intensity_level": "低", "progress": "增加剂量", "focus": "动作稳定", "change": "小幅调整", "schedule": {}}
            text = progression.build_prompt(frame=frame, previous=frame, units={}, limits=[], age=12, context=None, record=view)
            self.assertIn(self.exam["JZ"], text)
            with patch.object(summary, "_facts_block", return_value=""):
                text = summary.build_prompt(week_frames=[], week_units=[], values={}, age=12, context=None, record=view)
                self.assertIn("左眼视力：4.6", text)
        self.assertIn("ZYJSL", profile_prompt.build_user_prompt(view, profile_grading.offline(view)))


if __name__ == "__main__":
    unittest.main()
