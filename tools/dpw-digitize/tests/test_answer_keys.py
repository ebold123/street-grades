"""Regression test against the hand-checked answer keys in tests/answer_keys/.

Needs a work folder where the sheets have been run (set DPW_TEST_WORK, for example
~/dpw-work or a workflow run's merged artifacts). Skipped otherwise, and for sheets
with no answer key yet. The one hard rule: no wrong value may be accepted. Minimum
recall per sheet can be set in tests/answer_keys/thresholds.json.
"""

import json
import os
from pathlib import Path

import pytest

from dpw_digitize import score
from dpw_digitize.work import Work

WORK = os.environ.get("DPW_TEST_WORK")
KEYS = sorted(score.keys_dir().glob("*.csv"))


@pytest.mark.skipif(not WORK, reason="DPW_TEST_WORK not set")
@pytest.mark.skipif(not KEYS, reason="no answer keys yet")
@pytest.mark.parametrize("key", KEYS, ids=[k.stem for k in KEYS])
def test_answer_key(key):
    work = Work(Path(WORK).expanduser())
    sheet = key.stem
    if not work.has_step(sheet, "check"):
        pytest.skip(f"sheet {sheet} not run in {WORK}")
    result = score.score(work, sheet, key)
    assert result["accepted_wrong"] == 0 and result["false_detections_accepted"] == 0, result["wrong"]
    thresholds_path = score.keys_dir() / "thresholds.json"
    thresholds = json.loads(thresholds_path.read_text()) if thresholds_path.exists() else {}
    if sheet in thresholds:
        assert result["recall"] >= thresholds[sheet]["min_recall"], result
