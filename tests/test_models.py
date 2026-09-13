from __future__ import annotations

import pytest
from pydantic import ValidationError

from hp.models import Motion, Plan
from tests.conftest import make_plan_dict


def test_valid_plan():
    plan = Plan.model_validate(make_plan_dict())
    assert plan.video_id == "20260707_01_test-video"
    assert plan.formats is None
    assert plan.effective_formats(["tiktok"]) == ["tiktok"]


def test_plan_formats_field():
    plan = Plan.model_validate(
        make_plan_dict(formats=["tiktok", "youtube_horizontal"])
    )
    assert plan.effective_formats() == ["tiktok", "youtube_horizontal"]


def test_plan_formats_alias_ok():
    plan = Plan.model_validate(make_plan_dict(formats=["all"]))
    assert plan.formats == ["all"]


def test_plan_formats_unknown_rejected():
    with pytest.raises(ValidationError, match="未知のフォーマット"):
        Plan.model_validate(make_plan_dict(formats=["instagram"]))


def test_bad_video_id():
    with pytest.raises(ValidationError, match="video_id"):
        Plan.model_validate(make_plan_dict(video_id="BAD_ID"))


def test_cut_numbering_must_be_sequential():
    d = make_plan_dict()
    d["cuts"][2]["cut_no"] = 5
    with pytest.raises(ValidationError, match="連番"):
        Plan.model_validate(d)


def test_hook_i2v_requires_hero_and_cut1():
    d = make_plan_dict()
    d["cuts"][1]["image_source"] = "HOOK_I2V"
    d["cuts"][1]["image_prompt"] = "hook prompt"
    with pytest.raises(ValidationError, match="HOOK_I2V"):
        Plan.model_validate(d)

    d2 = make_plan_dict(hero=True)
    d2["cuts"][0]["image_source"] = "HOOK_I2V"
    d2["cuts"][0]["image_prompt"] = "hook prompt"
    plan = Plan.model_validate(d2)
    assert plan.hero


def test_lib_requires_query():
    d = make_plan_dict()
    d["cuts"][0]["image_source"] = "LIB"
    d["cuts"][0]["lib_query"] = ""
    with pytest.raises(ValidationError, match="lib_query"):
        Plan.model_validate(d)


def test_motion_rotation():
    d = make_plan_dict()
    plan = Plan.model_validate(d)
    motions = [c.resolved_motion(i) for i, c in enumerate(plan.cuts)]
    assert motions == [Motion.ZOOM_IN, Motion.ZOOM_OUT, Motion.PAN_LR]


def test_subtitle_fallback_uses_full_line():
    # 未指定時はlineをそのまま使う（長文はsubs側で複数キューに時分割される）
    d = make_plan_dict()
    d["cuts"][0]["subtitle"] = None
    plan = Plan.model_validate(d)
    assert plan.cuts[0].resolved_subtitle() == d["cuts"][0]["line"]
