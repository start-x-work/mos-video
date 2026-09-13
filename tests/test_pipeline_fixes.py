"""監査で確定した不具合の回帰テスト。"""

from __future__ import annotations

import csv

from hp.assemble import build_timeline, pick_bgm
from hp.costs import Ledger
from hp.ingest import load_status, save_status
from hp.match import match_cuts
from hp.models import Plan, Status, VideoStatus
from hp.remote import PullOutcome
from hp.pipeline import _should_reuse_existing_render, process_video, run_batch
from hp.tts.base import TTSResult
from hp.util import run_cmd
from tests.conftest import StubTTSAdapter, add_images, make_plan_dict, write_plan


def _make_bgm(path, duration=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency=220:duration={duration}",
         "-b:a", "64k", str(path)]
    )
    return path


def test_no_deliver_keeps_rendered_then_normal_run_delivers(project, config, fake_rclone):
    """HIGH: --no-deliver後の通常runがdeliverから再開すること（DELIVERED固着の回帰）。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    r1 = process_video(plan_path, config, tts_adapter=StubTTSAdapter(), skip_deliver=True)
    assert r1.status == Status.RENDERED, r1.error
    assert not list(fake_rclone.rglob("final.mp4"))  # まだ転送されていない

    r2 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert r2.status == Status.DELIVERED, r2.error
    assert list(fake_rclone.rglob("final.mp4"))  # 今度は転送された
    csv_path = config.root / "data" / "ledger.csv"
    with csv_path.open("r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["status"] == "DELIVERED"  # MEDIUM: RENDERED固着の回帰


def test_watch_gate_waits_for_all_assets(project, config, fake_rclone):
    """HIGH: only_complete=Trueは素材が揃うまで処理せず、状態も変えない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1])  # cut02/03未投下

    batch = run_batch(config, date="20260707", tts_adapter=StubTTSAdapter(),
                      only_complete=True)
    assert batch.results == []  # 処理も失敗記録もされない（次のポーリング待ち）

    add_images(project, plan_dict["video_id"], [2, 3])  # 素材が揃った
    batch2 = run_batch(config, date="20260707", tts_adapter=StubTTSAdapter(),
                       only_complete=True)
    assert len(batch2.results) == 1
    assert batch2.results[0].status == Status.DELIVERED


def test_tts_cache_invalidated_on_line_change(project, config, fake_rclone):
    """MEDIUM: planのline修正後は旧音声を使い回さない（キャッシュキーにテキスト）。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    vid = plan_dict["video_id"]
    add_images(project, vid, [1, 2, 3])

    class CountingTTS(StubTTSAdapter):
        calls = 0

        def synthesize(self, text, out_path):
            CountingTTS.calls += 1
            return super().synthesize(text, out_path)

    r1 = process_video(plan_path, config, tts_adapter=CountingTTS())
    assert r1.status == Status.DELIVERED, r1.error
    calls_first = CountingTTS.calls
    assert calls_first == 3

    # line修正 → force再実行 → 該当カットのみ再合成される
    plan_dict["cuts"][0]["line"] = "修正されたナレーションです。"
    write_plan(project, plan_dict)
    r2 = process_video(plan_path, config, tts_adapter=CountingTTS(), force=True)
    assert r2.status == Status.DELIVERED, r2.error
    assert CountingTTS.calls == calls_first + 1  # cut01のみ再合成


def test_bgm_missing_falls_back_with_warning(project, config):
    """LOW: bgm指定ミスは警告つきでランダム代替（無警告の無音納品を防ぐ）。"""
    _make_bgm(config.path("assets_bgm") / "actual.mp3")
    plan = Plan.model_validate(make_plan_dict(bgm="typo.mp3"))
    path, warn = pick_bgm(plan, config.path("assets_bgm"))
    assert path is not None and path.name == "actual.mp3"
    assert warn and "typo.mp3" in warn

    # 代替も無い場合はBGMなし＋警告
    plan2 = Plan.model_validate(make_plan_dict(bgm="typo.mp3"))
    empty_dir = config.path("assets_bgm") / "empty"
    empty_dir.mkdir()
    path2, warn2 = pick_bgm(plan2, empty_dir)
    assert path2 is None
    assert warn2 and "BGMなし" in warn2


def test_e2e_bgm_mix_branch(project, config, fake_rclone):
    """受け入れ基準1のBGM要素: amix経路が実際に通ること。"""
    _make_bgm(config.path("assets_bgm") / "bgm01.mp3")
    plan_dict = make_plan_dict(formats=["tiktok"], bgm="bgm01.mp3")
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    final = next(config.path("outbox").rglob("tiktok/final.mp4"))
    proc = run_cmd(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=codec_type", "-of", "csv=p=0", str(final)]
    )
    assert "audio" in proc.stdout


def test_low_res_image_warns(project, config):
    """MEDIUM: source_image_min_px未満の短辺画像は警告される。"""
    from hp.match import match_cuts
    from tests.conftest import make_test_image

    plan = Plan.model_validate(make_plan_dict())
    img_dir = project / "inbox" / "images" / plan.video_id
    make_test_image(img_dir / "cut01.png", 512, 912)  # 低解像度
    make_test_image(img_dir / "cut02.png", 1080, 1920)
    make_test_image(img_dir / "cut03.png", 1080, 1920)

    result = match_cuts(plan, img_dir, config.path("library"), "2026-07-07",
                        min_px=config.video.source_image_min_px)
    assert any("短辺512px" in w for w in result.warnings)


def test_ingest_failure_recorded_in_status(project, config):
    """LOW: plan検証NGもstatusに記録され、日次レポートの失敗一覧に載る。"""
    p = project / "inbox" / "plans" / "20260707_09_broken.json"
    p.write_text("{ broken json", encoding="utf-8")

    batch = run_batch(config, date="20260707", tts_adapter=StubTTSAdapter())
    assert batch.results[0].status == Status.FAILED

    from hp.ingest import load_status

    st = load_status(config.path("data") / "status", "20260707_09_broken")
    assert st is not None
    assert st.failed_step == "ingest"

    from hp.report import build_daily_report

    html = build_daily_report(config, "20260707").read_text(encoding="utf-8")
    assert "20260707_09_broken" in html


def test_square_alias_and_margin_fallback(config):
    """MEDIUM: squareエイリアスが有効・subtitle_margin_v省略時はconfigフォールバック。"""
    from hp.formats import FormatPreset, resolve_formats
    from hp.subs import build_cues, write_ass
    from hp.config import SubtitleConfig
    import tempfile
    from pathlib import Path

    keys = [p.key for p in resolve_formats(["square"])]
    assert keys == ["instagram_feed_square"]

    fmt = FormatPreset(key="x", label="x", width=720, height=1280,
                       orientation="vertical")  # subtitle_margin_v省略
    cues = build_cues(["字幕"], [(0.0, 1.0)], 13, 2)
    with tempfile.TemporaryDirectory() as d:
        content = write_ass(cues, Path(d) / "t.ass", fmt,
                            SubtitleConfig()).read_text()
    assert ",64,1" in content  # config既定margin_v=64が使われる


def _make_hook(project, video_id, duration=2):
    """{video_id}_hook.mp4 を inbox/images/{video_id}/ に作る。"""
    path = project / "inbox" / "images" / video_id / f"{video_id}_hook.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"testsrc=size=320x180:rate=30:duration={duration}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    )
    return path


def _timeline_for(project, config, plan_dict):
    plan = Plan(**plan_dict)
    matched = match_cuts(
        plan,
        project / "inbox" / "images" / plan.video_id,
        config.path("library"),
        "2026-07-29",
    )
    tts = {
        mc.cut.cut_no: TTSResult(audio_path=project / "x.mp3", duration_sec=1.0, words=[])
        for mc in matched.cuts
    }
    return matched, build_timeline(plan, matched, tts, config)


def test_watch_all_dates_picks_cross_day_plan(project, config, fake_rclone):
    """HIGH: watchはvideo_idの日付が本日でなくても素材完了planを処理する。

    回帰: run_batchが本日(YYYYMMDD)だけを走査していたため、Consoleで前日投入・
    翌日に素材完了したplanがPROCESSINGのまま永久に進まなかった。
    """
    plan_dict = make_plan_dict(video_id="20260101_01_cross-day", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    scoped = run_batch(config, date="20260809", only_complete=True)
    assert scoped.results == []

    batch = run_batch(config, only_complete=True, all_dates=True)
    assert len(batch.results) == 1
    assert batch.results[0].video_id == "20260101_01_cross-day"


def test_run_follows_up_pulled_cross_day_plan(project, config, fake_rclone):
    """HIGH: hp run は pull_queue が返した日跨ぎ PROCESSING を follow-up 処理する。

    回帰: PROCESSING+ローカルplan は素材同期のみで pulled に載らず、
    本日分 run_batch だけでは永久に PROCESSING のままだった。
    """
    plan_dict = make_plan_dict(video_id="20260101_02_cross-day", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    today_batch = run_batch(config, date="20260811", tts_adapter=StubTTSAdapter())
    assert today_batch.results == []

    pulled = PullOutcome(video_ids=["20260101_02_cross-day"])
    results = list(today_batch.results)
    for vid in pulled.video_ids:
        need_force = vid in pulled.reprocess
        existing = next((r for r in results if r.video_id == vid), None)
        if existing is None or (vid in pulled.reprocess and existing.status == Status.DELIVERED):
            extra = run_batch(
                config, video_id=vid, force=need_force, tts_adapter=StubTTSAdapter()
            )
            if extra.results:
                results = [r for r in results if r.video_id != vid] + extra.results

    assert len(results) == 1
    assert results[0].status == Status.DELIVERED


def test_hook_cut01_not_reported_as_missing(project, config):
    """HIGH: hook動画で差し替わるcut01を「画像なし・スキップ」と誤報しないこと。

    回帰: matchはHOOK_I2V宣言時しかhookを認識せず、build_timelineは
    「cut01かつhook動画あり」で差し替えていた。この食い違いにより、
    映像はhookで正しく作られるのにレポートには
    「cut01: 画像なし…スキップ」が出て needed_images にも載っていた。
    """
    plan_dict = make_plan_dict(formats=["tiktok"])  # cut01は image_source=GEMINI
    add_images(project, plan_dict["video_id"], [2, 3])  # cut01の静止画は置かない
    _make_hook(project, plan_dict["video_id"])

    matched, timeline = _timeline_for(project, config, plan_dict)

    assert matched.cuts[0].source == "hook"
    assert timeline.cuts[0].use_hook is True
    assert not any("cut01" in w and "スキップ" in w for w in matched.warnings)
    assert 1 not in matched.missing_cut_nos


def test_hook_supersedes_cut01_image_with_warning(project, config):
    """hook動画とcut01画像が両方ある場合はhookが勝ち、未使用画像を警告すること。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    _make_hook(project, plan_dict["video_id"])

    matched, timeline = _timeline_for(project, config, plan_dict)

    assert matched.cuts[0].source == "hook"
    assert matched.cuts[0].image_path is None  # 差し替えで使われない
    assert timeline.cuts[0].use_hook is True
    assert any("cut01.png" in w and "使用しません" in w for w in matched.warnings)


def test_hook_video_is_used_when_plan_declares_hook_i2v(project, config):
    """HOOK_I2Vを明示したcut01は従来どおりhook動画で差し替わること。"""
    plan_dict = make_plan_dict(hero=True, formats=["tiktok"])
    plan_dict["cuts"][0]["image_source"] = "HOOK_I2V"
    plan_dict["cuts"][0]["image_prompt"] = "hook prompt"
    add_images(project, plan_dict["video_id"], [2, 3])  # cut01の静止画は無し
    _make_hook(project, plan_dict["video_id"])

    _, timeline = _timeline_for(project, config, plan_dict)

    assert timeline.cuts[0].use_hook is True


def test_should_reuse_existing_render_after_failed_deliver_only():
    """FAILED(deliver) は final 再利用可、FAILED(render) は再レンダ必須。"""
    assert _should_reuse_existing_render("deliver")
    assert not _should_reuse_existing_render("render")
    assert _should_reuse_existing_render(None, Status.RENDERED)
    assert not _should_reuse_existing_render(None, Status.ASSETS_READY)


def test_failed_render_retry_does_not_skip_stale_final(project, config, fake_rclone):
    """HIGH: FAILED(render) の Console 再キューで古い final.mp4 を再利用しない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    date_str = vid[:8]
    out_dir = config.path("outbox") / date_str / vid / "tiktok"
    out_dir.mkdir(parents=True, exist_ok=True)
    stale = out_dir / "final.mp4"
    stale.write_bytes(b"stale-corrupt-final")
    save_status(
        config.path("data") / "status",
        VideoStatus(
            video_id=vid,
            status=Status.FAILED,
            failed_step="render",
            failed_reason="ffmpeg error",
        ),
    )

    result = process_video(
        config.path("inbox_plans") / f"{vid}.json",
        config,
        tts_adapter=StubTTSAdapter(),
    )
    assert result.status == Status.DELIVERED, result.error
    assert stale.stat().st_size > len(b"stale-corrupt-final")


def test_console_pull_merge_waits_for_complete_assets(project, config):
    """HIGH: Console pull の follow-up は watch と同様に素材未完了 plan を処理しない。"""
    plan_dict = make_plan_dict(video_id="20260101_03_partial", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1])  # cut02/03 不足

    pulled = PullOutcome(video_ids=[plan_dict["video_id"]])
    batch = run_batch(
        config,
        date="20260813",
        skip_video_ids=frozenset(pulled.video_ids),
    )
    results_by_id = {r.video_id: r for r in batch.results}
    for vid in pulled.video_ids:
        extra = run_batch(
            config,
            video_id=vid,
            only_complete=True,
            all_dates=True,
            tts_adapter=StubTTSAdapter(),
        )
        if extra.results:
            results_by_id[vid] = extra.results[0]
    assert plan_dict["video_id"] not in results_by_id

    eager = run_batch(
        config,
        video_id=plan_dict["video_id"],
        only_complete=False,
        all_dates=True,
        tts_adapter=StubTTSAdapter(),
    )
    assert len(eager.results) == 1
    assert any("流用" in w or "スキップ" in w for w in eager.results[0].warnings)


def test_run_batch_skips_pulled_ids_before_merge(project, config):
    """HIGH: hp run の先行 run_batch が Console pull 分を素材未完了のまま処理しない。"""
    plan_dict = make_plan_dict(video_id="20260816_01_pull", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1])  # cut02/03 不足

    pulled = PullOutcome(video_ids=[plan_dict["video_id"]])
    batch = run_batch(
        config,
        date="20260816",
        skip_video_ids=frozenset(pulled.video_ids),
        tts_adapter=StubTTSAdapter(),
    )
    assert batch.results == []


def test_rendered_requeue_forces_rerender(project, config, fake_rclone):
    """HIGH: RENDERED の Console 再キューで古い final.mp4 を再利用しない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]

    r1 = process_video(plan_path, config, tts_adapter=StubTTSAdapter(), skip_deliver=True)
    assert r1.status == Status.RENDERED, r1.error

    final_path = config.path("outbox") / vid[:8] / vid / "tiktok" / "final.mp4"
    assert final_path.exists()
    final_path.write_bytes(b"stale-after-requeue")

    plan_dict["cuts"][0]["line"] = "再キュー後の新しい台詞です。"
    write_plan(project, plan_dict)

    extra = run_batch(
        config,
        video_id=vid,
        force=True,
        tts_adapter=StubTTSAdapter(),
    )
    assert extra.results[0].status == Status.DELIVERED, extra.results[0].error
    assert final_path.stat().st_size != len(b"stale-after-requeue")
    assert final_path.read_bytes()[:4] != b"stal"


def test_assets_ready_interrupt_does_not_reuse_stale_final(project, config, fake_rclone):
    """HIGH: レンダ中断(ASSETS_READY)後は partial final.mp4 を再利用しない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    out_dir = config.path("outbox") / vid[:8] / vid / "tiktok"
    out_dir.mkdir(parents=True, exist_ok=True)
    stale = out_dir / "final.mp4"
    stale.write_bytes(b"partial-interrupted-final")
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.ASSETS_READY),
    )

    result = process_video(
        config.path("inbox_plans") / f"{vid}.json",
        config,
        tts_adapter=StubTTSAdapter(),
    )
    assert result.status == Status.DELIVERED, result.error
    assert stale.stat().st_size > len(b"partial-interrupted-final")


def test_watch_batch_skips_pulled_before_merge(project, config, fake_rclone):
    """HIGH: hp watch の先行 run_batch が Console pull 分を reprocess 前に処理しない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]

    r1 = process_video(plan_path, config, tts_adapter=StubTTSAdapter(), skip_deliver=True)
    assert r1.status == Status.RENDERED, r1.error

    final_path = config.path("outbox") / vid[:8] / vid / "tiktok" / "final.mp4"
    final_path.write_bytes(b"stale-before-watch-requeue")

    plan_dict["cuts"][0]["line"] = "watch再キュー後の台詞です。"
    write_plan(project, plan_dict)

    pulled = PullOutcome(video_ids=[vid], reprocess=frozenset({vid}))
    batch = run_batch(
        config,
        only_complete=True,
        all_dates=True,
        skip_video_ids=frozenset(pulled.video_ids),
        tts_adapter=StubTTSAdapter(),
    )
    assert vid not in {r.video_id for r in batch.results}
    assert not list(fake_rclone.rglob("final.mp4"))  # 先行バッチでは納品されない

    results_by_id = {r.video_id: r for r in batch.results}
    for pulled_vid in pulled.video_ids:
        need_force = pulled_vid in pulled.reprocess
        extra = run_batch(
            config,
            video_id=pulled_vid,
            force=need_force,
            only_complete=True,
            all_dates=True,
            tts_adapter=StubTTSAdapter(),
        )
        if extra.results:
            results_by_id[pulled_vid] = extra.results[0]
    assert results_by_id[vid].status == Status.DELIVERED
    assert final_path.stat().st_size != len(b"stale-before-watch-requeue")


def test_requeue_rerender_refreshes_thumbnail(project, config, fake_rclone):
    """P2: PLANNED 再キューで先頭 format を再レンダしたら force=False でも thumb.jpg を更新する。

    回帰: サムネ再生成が (missing or force) だけだと、再キュー再レンダ後も旧 thumb.jpg が
    残り、Console へ古いサムネが再送される。
    """
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]

    r1 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert r1.status == Status.DELIVERED, r1.error
    thumb = config.path("outbox") / vid[:8] / vid / "thumb.jpg"
    assert thumb.exists()
    thumb.write_bytes(b"stale-thumb")

    # 再キュー相当: ローカル status を PLANNED にリセット（remote.py の再キュー永続化と同じ）
    from hp.ingest import save_status
    from hp.models import VideoStatus
    save_status(config.path("data") / "status", VideoStatus(video_id=vid, status=Status.PLANNED))

    r2 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())  # force=False
    assert r2.status == Status.DELIVERED, r2.error
    assert thumb.read_bytes() != b"stale-thumb"  # 先頭formatを再レンダ→サムネ再生成


def test_thumbnail_failure_is_non_fatal(project, config, fake_rclone, monkeypatch):
    """P1回帰(EXDEV等): サムネ確定の失敗は動画を FAILED にせず、既存サムネを維持する。

    サムネはレポート用の付随物。thumb確定(replace)がEXDEV等で失敗しても、
    成功したレンダ・納品を巻き戻して FAILED(render) にしてはいけない。
    """
    from hp.ingest import save_status
    from hp.models import VideoStatus
    import hp.pipeline as pl

    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]

    r1 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert r1.status == Status.DELIVERED, r1.error
    thumb = config.path("outbox") / vid[:8] / vid / "thumb.jpg"
    assert thumb.exists()
    good = thumb.read_bytes()

    # 再キュー相当で再レンダ。サムネ生成コマンドだけ失敗させる（EXDEV/ffmpeg失敗を模擬）。
    save_status(config.path("data") / "status", VideoStatus(video_id=vid, status=Status.PLANNED))
    real_run_cmd = pl.run_cmd

    def flaky(cmd, *a, **k):
        if any("scale=270" in str(c) for c in cmd):
            raise RuntimeError("thumbnail boom")
        return real_run_cmd(cmd, *a, **k)

    monkeypatch.setattr(pl, "run_cmd", flaky)

    r2 = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert r2.status == Status.DELIVERED, r2.error   # 非致命: 納品は成功
    assert thumb.read_bytes() == good                # 既存サムネは維持
    assert not (config.path("outbox") / vid[:8] / vid / "thumb.tmp.jpg").exists()  # 孤児temp無し


def test_failed_deliver_requeue_rerenders_stale_final(project, config, fake_rclone):
    """HIGH: FAILED(deliver) の Console 再キューで plan 更新後も古い final を再利用しない。

    pull_queue が FAILED を PLANNED にリセットした後の process_video を検証する。
    """
    from hp.ingest import save_status
    from hp.models import VideoStatus

    plan_dict = make_plan_dict(formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    out_dir = config.path("outbox") / vid[:8] / vid / "tiktok"
    out_dir.mkdir(parents=True, exist_ok=True)
    stale = out_dir / "final.mp4"
    stale.write_bytes(b"stale-deliver-failed-final")

    plan_dict["cuts"][0]["line"] = "再キュー後に変えた台詞です。"
    write_plan(project, plan_dict)
    save_status(  # pull_queue のリセット後相当
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED),
    )

    result = process_video(
        config.path("inbox_plans") / f"{vid}.json", config, tts_adapter=StubTTSAdapter(),
    )
    assert result.status == Status.DELIVERED, result.error
    assert stale.stat().st_size > len(b"stale-deliver-failed-final")
    assert stale.read_bytes()[:4] != b"stal"


def test_console_deleted_plan_skipped_in_watch(project, config, fake_rclone):
    """HIGH(#38): Console で削除された console_managed plan は watch が制作・納品しない。"""
    plan_dict = make_plan_dict(video_id="20260820_01_deleted", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED, console_managed=True),
    )

    batch = run_batch(
        config,
        only_complete=True,
        all_dates=True,
        active_console_ids=frozenset(),  # Console 上に存在しない＝削除済み
        tts_adapter=StubTTSAdapter(),
    )
    assert batch.results == []  # 制作されない


def test_local_only_plan_processed_without_console_entry(project, config, fake_rclone):
    """ローカル専用 plan（console_managed=False）は削除検知の影響を受けず処理される。"""
    plan_dict = make_plan_dict(video_id="20260820_02_local", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])

    batch = run_batch(
        config,
        only_complete=True,
        all_dates=True,
        active_console_ids=frozenset(),  # Console 空でもローカル専用は処理する
        tts_adapter=StubTTSAdapter(),
    )
    assert len(batch.results) == 1
    assert batch.results[0].status == Status.DELIVERED


def test_merge_pulled_results_skips_deleted_pulled_plan(project, config, fake_rclone):
    """P1: pull 後に force 削除された plan は follow-up(_merge_pulled_results)でも
    active_console_ids フィルタでスキップされ、制作・納品されない。
    """
    from hp.cli import _merge_pulled_results
    from hp.pipeline import BatchResult

    plan_dict = make_plan_dict(video_id="20260820_04_pulled_deleted", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED, console_managed=True),
    )
    batch = BatchResult(date=vid[:8])
    pulled = PullOutcome(video_ids=[vid], reprocess=frozenset({vid}))

    merged = _merge_pulled_results(
        config, batch, pulled,
        force=False, formats_override=None, skip_deliver=False,
        only_complete=True, all_dates=True,
        active_console_ids=frozenset(),  # pull 後に削除された＝スナップショットに無い
        tts_adapter=StubTTSAdapter(),
    )
    assert merged.results == []  # 削除済みは follow-up でも作られない


def test_console_managed_plan_still_present_is_processed(project, config, fake_rclone):
    """console_managed でも Console 上に存在すれば通常どおり処理される（誤スキップ防止）。"""
    plan_dict = make_plan_dict(video_id="20260820_03_present", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED, console_managed=True),
    )

    batch = run_batch(
        config,
        only_complete=True,
        all_dates=True,
        active_console_ids=frozenset({vid}),  # Console 上に現存
        tts_adapter=StubTTSAdapter(),
    )
    assert len(batch.results) == 1
    assert batch.results[0].status == Status.DELIVERED


def test_run_batch_backfills_console_managed_for_board_plan(project, config, fake_rclone):
    """移行(backfill): #50 前に pull され console_managed=False の plan でも、現に Console
    板上にあれば印を付ける。以後 Console 削除で削除検知の対象になる。
    """
    from hp.ingest import load_status

    plan_dict = make_plan_dict(video_id="20260820_11_backfill", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    save_status(  # 移行前: 印なし
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED, console_managed=False),
    )

    batch = run_batch(
        config,
        only_complete=True,
        all_dates=True,
        active_console_ids=frozenset({vid}),  # 板上に現存
        tts_adapter=StubTTSAdapter(),
    )
    assert len(batch.results) == 1  # 板上なので処理される
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.console_managed is True  # 移行で印が付いた

    # 印が付いたので、以後 Console から消えれば削除検知でスキップされる
    batch2 = run_batch(
        config,
        video_id=vid,
        force=True,
        only_complete=False,
        all_dates=True,
        active_console_ids=frozenset(),  # 削除済み
        tts_adapter=StubTTSAdapter(),
    )
    assert batch2.results == []


def test_run_batch_skips_video_locked_by_other_worker(project, config, fake_rclone):
    """並行対策: 同一 video_id を別ワーカーが処理中（ロック保持）なら run_batch はスキップし、
    二重レンダ/二重納品しない。ロック解放後は通常どおり処理される。
    """
    import fcntl

    plan_dict = make_plan_dict(video_id="20260820_10_locked", formats=["tiktok"])
    write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]

    lock_dir = config.path("data") / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    holder = open(lock_dir / f"{vid}.lock", "w")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # 別ワーカーが保持中
    try:
        batch = run_batch(
            config, only_complete=True, all_dates=True, tts_adapter=StubTTSAdapter(),
        )
        assert batch.results == []  # ロック取得できず処理されない
        assert not list(fake_rclone.rglob("final.mp4"))  # 二重納品なし
    finally:
        fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
        holder.close()

    # ロック解放後は通常どおり処理・納品される
    batch2 = run_batch(
        config, only_complete=True, all_dates=True, tts_adapter=StubTTSAdapter(),
    )
    assert len(batch2.results) == 1
    assert batch2.results[0].status == Status.DELIVERED


def test_process_video_aborts_deliver_when_requeued_during_render(project, config, fake_rclone):
    """HIGH: レンダ中の並行 ↺QUEUED(claim) で claim トークンが更新されたら、古い plan の
    納品と DELIVERED 上書きを止める（flock は pull_queue を排他しないための補完）。
    """
    import threading

    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1, 2, 3])
    vid = plan_dict["video_id"]
    status_dir = config.path("data") / "status"
    save_status(
        status_dir,
        VideoStatus(
            video_id=vid, status=Status.PLANNED, console_managed=True,
            claim_updated_at="t1",
        ),
    )

    gate = threading.Event()
    released = threading.Event()

    class SlowTTS(StubTTSAdapter):
        def synthesize(self, text, out_path):
            gate.set()  # レンダが TTS に入った＝match 済み
            released.wait(timeout=5)
            return super().synthesize(text, out_path)

    result_holder: list = []

    def run_render():
        result_holder.append(
            process_video(plan_path, config, tts_adapter=SlowTTS())
        )

    t = threading.Thread(target=run_render)
    t.start()
    assert gate.wait(timeout=10), "レンダスレッドが TTS に到達しなかった"

    # 並行 pull_queue の再キュー claim を模擬: トークン更新＋status リセット
    save_status(
        status_dir,
        VideoStatus(
            video_id=vid, status=Status.PLANNED, console_managed=True,
            claim_updated_at="t2",
        ),
    )
    released.set()
    t.join(timeout=120)

    assert result_holder, "process_video が完了しなかった"
    result = result_holder[0]
    assert result.status == Status.PLANNED
    assert not list(fake_rclone.rglob("final.mp4"))  # 古い render を納品しない
    local = load_status(status_dir, vid)
    assert local is not None and local.claim_updated_at == "t2"


def test_process_video_rejects_mismatched_filename(project, config, fake_rclone):
    """1 plan=1 ファイルの不変条件: ファイル名 stem と plan.video_id が食い違う plan は
    ロックキー/宛先の不整合を招くため ingest 直後に弾く（二重納品の抜け穴を塞ぐ）。
    """
    import json

    import pytest

    plan_dict = make_plan_dict(video_id="20260820_20_real", formats=["tiktok"])
    wrong_path = config.path("inbox_plans") / "20260820_20_wrong.json"
    wrong_path.parent.mkdir(parents=True, exist_ok=True)
    wrong_path.write_text(json.dumps(plan_dict, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        process_video(wrong_path, config, tts_adapter=StubTTSAdapter())


def test_run_batch_ingest_failure_preserves_console_managed_and_claim_token(
    project, config,
):
    """#68: ingest 検証NG時も console_managed と claim トークンを消さない。

    run_batch の外側 except は従来 VideoStatus を新規作成して save しており、
    console_managed/claim_updated_at が落ちる。削除検知が無効化され、楽観ロック
    なしの FAILED push が Console の再キュー(QUEUED)を握り潰す恐れがある。
    """
    vid = "20260820_21_broken"
    status_dir = config.path("data") / "status"
    save_status(
        status_dir,
        VideoStatus(
            video_id=vid, status=Status.PLANNED, console_managed=True,
            claim_updated_at="t_claim",
        ),
    )
    broken = config.path("inbox_plans") / f"{vid}.json"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("{ broken json", encoding="utf-8")

    batch = run_batch(config, video_id=vid, tts_adapter=StubTTSAdapter())
    assert len(batch.results) == 1
    assert batch.results[0].status == Status.FAILED

    st = load_status(status_dir, vid)
    assert st is not None
    assert st.status == Status.FAILED
    assert st.console_managed is True
    assert st.claim_updated_at == "t_claim"
    assert st.failed_step == "ingest"


def test_run_batch_skips_video_deleted_mid_batch(project, config, fake_rclone, monkeypatch):
    """#70: 同一 poll 内で先頭 plan のレンダ中に Console から削除された plan を、
    後続 plan 処理前の active_console_ids 再取得でスキップする。
    """
    config.console.enabled = False
    plan_a = make_plan_dict(video_id="20260820_20_a", formats=["tiktok"])
    plan_b = make_plan_dict(video_id="20260820_21_b", formats=["tiktok"])
    write_plan(project, plan_a)
    write_plan(project, plan_b)
    add_images(project, plan_a["video_id"], [1, 2, 3])
    add_images(project, plan_b["video_id"], [1, 2, 3])
    for vid in (plan_a["video_id"], plan_b["video_id"]):
        save_status(
            config.path("data") / "status",
            VideoStatus(video_id=vid, status=Status.PLANNED, console_managed=True),
        )

    live_ids = {plan_a["video_id"], plan_b["video_id"]}

    class SlowTTS(StubTTSAdapter):
        def synthesize(self, text, out_path):
            if not hasattr(self, "_pruned"):
                self._pruned = True
                live_ids.discard(plan_b["video_id"])
            return super().synthesize(text, out_path)

    batch = run_batch(
        config,
        only_complete=True,
        all_dates=True,
        active_console_ids=lambda: frozenset(live_ids),
        tts_adapter=SlowTTS(),
    )
    by_id = {r.video_id: r for r in batch.results}
    assert by_id[plan_a["video_id"]].status == Status.DELIVERED
    assert plan_b["video_id"] not in by_id
