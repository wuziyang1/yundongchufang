import unittest
from app.services.kb import standards
from app.services.profile_grading import beijing_exam


class ExamDisplayTest(unittest.TestCase):
    def test_school_grades_and_missing_scores(self):
        for grade in standards.GRADES:
            assessment = standards.Assessment(sex='男', grade=grade, grade_inferred=False)
            self.assertEqual(beijing_exam(assessment), None if grade.startswith('高') else {'score': None})
            assessment.total = 78.5
            self.assertEqual(beijing_exam(assessment), None if grade.startswith('高') else {'score': 8.5})
        assessment.grade = '六年级'
        assessment.grade_inferred = True
        self.assertIsNone(beijing_exam(assessment))

    def test_score_boundaries(self):
        assessment = standards.Assessment(sex='女', grade='三年级', grade_inferred=False)
        for score, expected in [(0,5.5),(59.9,5.5),(60,7),(65,7.5),(70,8),(75,8.5),(79.9,8.5),(80,10),(100,10)]:
            assessment.total = score
            self.assertEqual(beijing_exam(assessment), {'score': expected})
