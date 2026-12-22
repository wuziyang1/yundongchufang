"""数据团队 JSON 封装的成功与筛查阻断路径。"""

from __future__ import annotations

import os
from unittest import TestCase

os.environ["LLM_PROVIDER"] = "mock"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


SCREENING = {
    "acute_warning": "没有",
    "exercise_cardiac_symptoms": "没有",
    "family_cardiac_history": "没有",
    "medical_restrictions": "没有",
    "injury_pain_concussion": "没有",
    "current_illness": "没有",
}


class JsonRoutesTests(TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        self.record = {
            "student_id": "API_EXAMPLE_001",
            "name": "脱敏示例",
            "physical_exam": {"XB": "男", "NL": "12", "SCHOOL_GRADE": "小学六年级"},
            "health_screening": SCREENING.copy(),
        }

    def test_profile_returns_final_json(self) -> None:
        response = self.client.post("/api/v1/profile", json={"record": self.record})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIsNone(body["screening"])
        self.assertEqual(body["profile"]["student_id"], self.record["student_id"])
        self.assertIn("fitness_dimensions", body["profile"])

    def test_prescription_returns_final_json(self) -> None:
        response = self.client.post("/api/v1/prescription", json={"record": self.record})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "completed")
        self.assertIsNone(body["screening"])
        self.assertEqual(body["prescription"]["student_id"], self.record["student_id"])
        self.assertEqual(len(body["prescription"]["weekly_plan"]), 4)

    def test_unknown_screening_does_not_return_prescription(self) -> None:
        self.record["health_screening"]["current_illness"] = "不清楚"
        response = self.client.post("/api/v1/prescription", json={"record": self.record})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "screening_required")
        self.assertEqual(body["screening"]["kind"], "supplement")
        self.assertIsNone(body["prescription"])
