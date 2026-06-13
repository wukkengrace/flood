"""Unit test: _extract_consensus_score parser with various DeepSeek-R1 formats."""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from agents import _extract_consensus_score

tests = [
    # (description, input_text, expected_score, severity)
    ("Exact match", "CONSENSUS_SCORE: 85", 85.0, "Low"),
    ("With underscores", "CONSENSUS_SCORE: 120", 120.0, "Low"),
    ("With /150", "Score: 95/150", 95.0, "Low"),
    ("Markdown bold", "**CONSENSUS_SCORE:** 110", 110.0, "Low"),
    ("With equals", "CONSENSUS_SCORE = 75", 75.0, "Low"),
    ("Mixed case", "consensus_score: 130", 130.0, "Low"),
    ("Score out of 150", "Score: 88 out of 150", 88.0, "Low"),
    ("Priority score", "Priority Score: 105", 105.0, "Low"),
    ("Inside think block", "<think>Let me calculate...\nCONSENSUS_SCORE: 92\n</think>\nVERDICT: APPROVED", 92.0, "Low"),
    ("Bare number with context", "VERDICT: APPROVED\nREASONING: ...\n85", 85.0, "Low"),
    ("DeepSeek multiline", "VERDICT: APPROVED\nCONSENSUS_SCORE: 115\nLEGAL_CITATION: Section 34\nREASONING: Critical flood", 115.0, "Low"),
    ("Fallback Critical", "Some random text with no score", 120.0, "Critical"),
    ("Fallback High", "Some random text with no score", 95.0, "High"),
    ("Fallback Medium", "Some random text with no score", 65.0, "Medium"),
    ("Fallback Low", "Some random text with no score", 40.0, "Low"),
    ("Empty string", "", 40.0, "Low"),
    ("Consensus in text", "The consensus score is 78 based on severity", 78.0, "Low"),
]

passed = 0
failed = 0
for desc, text, expected, sev in tests:
    result = _extract_consensus_score(text, sev)
    status = "PASS" if result == expected else "FAIL"
    if status == "FAIL":
        print(f"  [{status}] {desc}: got {result}, expected {expected}")
        failed += 1
    else:
        print(f"  [{status}] {desc}: {result}")
        passed += 1

print(f"\nResults: {passed} passed, {failed} failed out of {len(tests)}")
if failed == 0:
    print("ALL TESTS PASSED")
