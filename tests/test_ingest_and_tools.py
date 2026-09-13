from __future__ import annotations

import json

import pytest

from hp.daily_generator import build_p1_prompt, build_p2_prompt, next_video_id_prefix
from hp.inbox_sync import normalize_flat_images
from hp.ingest import PlanValidationError, ingest_plan, load_plan, load_status
from hp.models import Plan, Status
from hp.sheet import build_sheet
from tests.conftest import make_plan_dict, make_test_image, write_plan


def test_load_plan_reports_json_line(project, config):
    p = project / "inbox" / "plans" / "20260707_01_broken.json"
    p.write_text('{\n  "schema_version": "1.0",\n  broken\n}', encoding="utf-8")
    with pytest.raises(PlanValidationError, match="3行目"):
        load_plan(p)


def test_load_plan_reports_field_path(project, config):
    d = make_plan_dict()
    d["cuts"][1]["line"] = ""
    p = write_plan(project, d)
    with pytest.raises(PlanValidationError, match="cuts.1.line"):
        load_plan(p)


def test_ingest_initializes_status(project, config):
    p = write_plan(project, make_plan_dict())
    plan, status = ingest_plan(p, config.path("data") / "status")
    assert status.status == Status.PLANNED
    loaded = load_status(config.path("data") / "status", plan.video_id)
    assert loaded and loaded.status == Status.PLANNED


def test_daily_generator_p1(config):
    p1 = build_p1_prompt(config, n=6, hero_n=2, themes="仕組み化")
    assert "6 本" in p1
    assert "2 本" in p1
    assert "仕組み化" in p1
    assert "STYLE_PRESET" in p1


def test_daily_generator_p2_model_adapters(config):
    base = build_p2_prompt(config, "20260707_01_test", model="claude")
    gpt = build_p2_prompt(config, "20260707_01_test", model="gpt")
    gemini = build_p2_prompt(config, "20260707_01_test", model="gemini")
    assert "マークダウン記法を使わない" in gpt
    assert "素のJSON" in gemini
    assert "formats" in base
    assert json.dumps(config.video.default_formats, ensure_ascii=False) in base


def test_next_video_id_prefix(project, config):
    assert next_video_id_prefix(config, "20260707") == "20260707_01_"
    write_plan(project, make_plan_dict("20260707_03_existing"))
    assert next_video_id_prefix(config, "20260707") == "20260707_04_"


def test_sheet_generation(project, config):
    d = make_plan_dict()
    d["cuts"][0]["image_source"] = "LIB"
    d["cuts"][0]["lib_query"] = "dark 存在しないタグ"
    plan = Plan.model_validate(d)
    sheet = build_sheet(plan, config)
    assert "画像生成シート" in sheet
    assert "該当なし" in sheet  # LIB未ヒット
    assert "9:16 vertical" in sheet  # 既定フォーマットは縦
    assert "cut02.png" in sheet


def test_sheet_horizontal_suffix(project, config):
    d = make_plan_dict(formats=["youtube_horizontal"])
    plan = Plan.model_validate(d)
    sheet = build_sheet(plan, config)
    assert "16:9 horizontal" in sheet


def test_normalize_flat_images(project, config):
    inbox = config.path("inbox_images")
    make_test_image(inbox / "20260707_01_test-video_cut01.png", 100, 100)
    make_test_image(inbox / "20260707_01_test-video_cut02.png", 100, 100)
    (inbox / "20260707_01_test-video_hook.mp4").write_bytes(b"dummy")
    (inbox / "unrelated.png").write_bytes(b"dummy")

    moved = normalize_flat_images(inbox)
    assert len(moved) == 3
    assert (inbox / "20260707_01_test-video" / "cut01.png").exists()
    assert (inbox / "20260707_01_test-video" / "20260707_01_test-video_hook.mp4").exists()
    assert (inbox / "unrelated.png").exists()  # 規約外はそのまま
