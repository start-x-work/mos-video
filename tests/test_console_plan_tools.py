"""コンソール（site/app/plan-tools.js）の回帰テストをpytestから実行する。

AIの回答のゆらぎ（字数超過・番号飛び・書式ゆれ）を貼っても投入まで進めることを、
ページ側の自動修復＋ページ/サーバー両方の検証で保証する。本体は JS のため node で走らせる。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "console_plan_tools.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い環境ではスキップ")
def test_console_plan_tools():
    proc = subprocess.run(
        ["node", str(HARNESS)], cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
