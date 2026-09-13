"""受け入れ基準（00 §6）のe2e検証。

TTSはスタブ（ネットワーク不要）、DriveはfakeRcloneシムで代替する。
"""

from __future__ import annotations

import csv
import json

from hp.costs import Ledger
from hp.models import Status
from hp.pipeline import process_video, run_batch
from hp.util import now_local, run_cmd
from tests.conftest import StubTTSAdapter, add_images, make_plan_dict, write_plan


def _video_dims(path) -> tuple[int, int]:
    proc = run_cmd(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(path),
        ]
    )
    w, h = proc.stdout.strip().split("x")
    return int(w), int(h)


def _has_audio(path) -> bool:
    proc = run_cmd(
        [
            "ffprobe", "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path),
        ]
    )
    return "audio" in proc.stdout


def test_e2e_multi_format_render(project, config, fake_rclone):
    """基準1+5+多フォーマット: 1コマンドで3フォーマットのmp4・caption・cost.json・台帳。"""
    plan_dict = make_plan_dict(
        formats=["tiktok", "youtube_horizontal", "instagram_feed_square"]
    )
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    assert result.formats_rendered == [
        "tiktok", "youtube_horizontal", "instagram_feed_square"
    ]

    out_root = next(config.path("outbox").iterdir()) / plan_dict["video_id"]
    dims = {
        "tiktok": (1080, 1920),
        "youtube_horizontal": (1920, 1080),
        "instagram_feed_square": (1080, 1080),
    }
    for fmt_key, (w, h) in dims.items():
        final = out_root / fmt_key / "final.mp4"
        assert final.exists(), f"{fmt_key} が出力されていない"
        assert _video_dims(final) == (w, h)
        assert _has_audio(final)
        caption = (out_root / fmt_key / "caption.txt").read_text(encoding="utf-8")
        assert "投稿前チェックリスト" in caption
        assert "（必須）" in caption  # AIGCラベルのチェック行

    # cost.json: 手渡し素材は¥0
    cost = json.loads((out_root / "cost.json").read_text(encoding="utf-8"))
    assert cost["marginal_cost_jpy"] == 0
    assert set(cost["formats_rendered"]) == set(dims.keys())

    # ledger.csv 追記（BOM付きUTF-8）
    csv_path = config.root / "data" / "ledger.csv"
    with csv_path.open("r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["video_id"] == plan_dict["video_id"]
    assert rows[0]["marginal_cost_jpy"] == "0"
    assert rows[0]["aigc_label_checked"] == ""

    # fake Drive へ転送されている
    delivered = list(fake_rclone.rglob("final.mp4"))
    assert len(delivered) == 3


def test_e2e_idempotent_rerun(project, config, fake_rclone):
    """基準6: 同一入力の再実行で二重生成・二重計上が起きない。"""
    plan_dict = make_plan_dict()
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    r1 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert r1.status == Status.DELIVERED, r1.error

    ledger = Ledger(config.path("data"))
    count_before = len(ledger.entries())

    r2 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert r2.status == Status.DELIVERED
    assert len(ledger.entries()) == count_before  # 台帳追記なし

    csv_path = config.root / "data" / "ledger.csv"
    with csv_path.open("r", encoding="utf-8-sig") as f:
        assert len(list(csv.DictReader(f))) == 1  # CSVも1行のまま


def test_e2e_hook_replaces_cut01(project, config, fake_rclone):
    """基準2: {video_id}_hook.mp4 を置くと cut01 が実写クリップに差し替わる。"""
    plan_dict = make_plan_dict(hero=True)
    plan_dict["formats"] = ["tiktok"]
    plan_path = write_plan(project, plan_dict)
    vid = plan_dict["video_id"]
    add_images(project, vid, [2, 3])  # cut01の画像は置かない

    # 赤い横型実写風フックを生成（中央クロップされることを確認するため16:9で作る）
    hook = config.path("inbox_images") / vid / f"{vid}_hook.mp4"
    hook.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", "color=c=red:s=1280x720:d=2:r=30",
            "-pix_fmt", "yuv420p", str(hook),
        ]
    )

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    clip = config.path("work") / vid / "clips" / "tiktok" / "cut01.mp4"
    assert clip.exists()
    assert _video_dims(clip) == (1080, 1920)  # 9:16へ中央クロップ済み


def test_e2e_missing_cut_skipped_no_charge(project, config, fake_rclone):
    """基準3: 画像欠落カットはスキップ報告され、課金は発生しない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    vid = plan_dict["video_id"]
    add_images(project, vid, [2, 3])  # cut01なし（hookもなし）→前カット流用不可→スキップ

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    assert any("cut01" in w for w in result.warnings)

    ledger = Ledger(config.path("data"))
    assert ledger.month_paid_total_jpy(now_local().strftime("%Y-%m")) == 0
    # スキップされたcut01はクリップが生成されない
    assert not (config.path("work") / vid / "clips" / "tiktok" / "cut01.mp4").exists()


def test_e2e_batch_isolates_failures(project, config, fake_rclone):
    """NFR-04: 1本の失敗が当日バッチを止めない。"""
    ok = make_plan_dict("20260707_01_okvideo", formats=["tiktok"])
    ng = make_plan_dict("20260707_02_ngvideo", formats=["tiktok"])
    write_plan(project, ok)
    write_plan(project, ng)
    add_images(project, ok["video_id"], [1, 2, 3])
    # ngは素材ゼロ → 全カット不足で失敗

    batch = run_batch(config, date="20260707", tts_adapter=StubTTSAdapter())
    by_id = {r.video_id: r for r in batch.results}
    assert by_id["20260707_01_okvideo"].status == Status.DELIVERED
    assert by_id["20260707_02_ngvideo"].status == Status.FAILED
    assert "素材" in by_id["20260707_02_ngvideo"].error


def test_e2e_report_generation(project, config, fake_rclone):
    from hp.report import build_daily_report

    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    process_video(plan_path, config, tts_adapter=StubTTSAdapter())

    date_dir = next(config.path("outbox").iterdir()).name
    report = build_daily_report(config, date_dir)
    html = report.read_text(encoding="utf-8")
    assert plan_dict["video_id"] in html
    assert "¥0" in html  # 限界費用バッジ
    assert "--accent" in html  # デザイントークンが埋め込まれている
