from pathlib import Path
import runpy
import unittest

checks = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "validate-workloads.py"))


class WorkloadCheckTests(unittest.TestCase):
    def test_plain_and_fenced_expected_function_pass(self):
        code = "def add(a, b):\n    return a + b"
        self.assertTrue(checks["check_add_code"](code))
        self.assertTrue(checks["check_add_code"]("```python\n" + code + "\n```"))

    def test_wrong_or_extra_code_is_not_counted_as_correct(self):
        for code in ("def add(a,b): return a-b", "def add(a,b): return a+b\nprint('extra')",
                     "import os\ndef add(a,b): return a+b", "not Python code"):
            self.assertFalse(checks["check_add_code"](code))

    def test_document_answer_is_unique_and_present_in_correct_record(self):
        for count in (8, 24, 48, 400):
            prompt, answer = checks["document_case"](count)
            self.assertEqual(prompt.count(answer), 1)
            self.assertIn(f"Record {count // 2:03d}: access code {answer}.", prompt)
            self.assertEqual(prompt.count("access code ZX"), count)
