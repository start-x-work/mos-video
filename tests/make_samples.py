"""サンプル素材生成スクリプト（受け入れ基準1の手動確認用）。

使い方:
    python tests/make_samples.py            # 本日日付でサンプル1本を inbox に投入
    PYTHONPATH=src python -m hp validate    # 検証
    PYTHONPATH=src python -m hp run --no-deliver   # レンダリング（Drive転送なし）

edge-tts を使うためネットワークが必要。オフラインで試す場合は
pytest tests/test_e2e.py を利用（TTSスタブで完結）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CUTS = [
    ("頑張っているのに、なぜか成果が出ない状態には共通点があります。", "頑張るほど遅くなる理由"),
    ("原因は努力の量ではなく、判断が仕組みになっていないことです。", "原因は判断の未整備"),
    ("毎回ゼロから考える作業を、一度だけ型に変換します。", "一度だけ型に変換する"),
    ("型があると、判断は速くなり、質は落ちなくなります。", "速さと質は両立する"),
    ("今日ひとつだけ、繰り返している判断を書き出してみてください。", "まず1つ書き出す"),
    ("保存しておくと、明日の自分が助かります。", "保存して見返す"),
]

COLORS = ["0x1a1d24", "0x232838", "0x2d2438", "0x1f3030", "0x30281f", "0x24242e"]


def main() -> int:
    date = datetime.now().strftime("%Y%m%d")
    video_id = f"{date}_01_sample-shikumi"
    plan = {
        "schema_version": "1.0",
        "video_id": video_id,
        "title": "仕組み化が先、努力は後",
        "hero": False,
        "hook_text": "頑張るほど遅くなる",
        "cuts": [
            {
                "cut_no": i + 1,
                "line": line,
                "subtitle": subtitle,
                "image_source": "GEMINI",
                "image_prompt": f"sample prompt {i + 1}",
                "lib_query": "",
                "motion": "auto",
            }
            for i, (line, subtitle) in enumerate(CUTS)
        ],
        "bgm": "auto",
        "caption": {
            "ig": "頑張る前に、判断を仕組みにする。\n保存して、今日ひとつ書き出すところから。",
            "tiktok": "努力の前に仕組み化。\n繰り返す判断を1つ、型にしてみてください。",
            "youtube": "仕組み化の最初の一歩を60秒で。繰り返している判断をひとつ書き出すことから始めましょう。",
        },
        "formats": ["tiktok", "instagram_reels", "youtube_shorts"],
    }

    plans_dir = ROOT / "inbox" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    plan_path = plans_dir / f"{video_id}.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"plan: {plan_path}")

    images_dir = ROOT / "inbox" / "images" / video_id
    images_dir.mkdir(parents=True, exist_ok=True)
    for i in range(len(CUTS)):
        out = images_dir / f"cut{i + 1:02d}.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", f"color=c={COLORS[i % len(COLORS)]}:s=1350x2400:d=1",
                "-frames:v", "1", str(out),
            ],
            check=True, capture_output=True,
        )
        print(f"image: {out}")

    print(f"\n次のコマンド:\n  PYTHONPATH=src python -m hp validate --date {date}")
    print(f"  PYTHONPATH=src python -m hp run --date {date} --no-deliver")
    return 0


if __name__ == "__main__":
    sys.exit(main())
