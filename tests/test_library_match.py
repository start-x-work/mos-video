from __future__ import annotations

import time

from hp.library import add_to_library, load_index, search
from hp.match import match_cuts
from hp.models import Plan
from tests.conftest import add_images, make_plan_dict, make_test_image


def test_libadd_and_search(project, config):
    lib = config.path("library")
    img = make_test_image(project / "src1.png", 100, 100)
    entry = add_to_library(lib, img, ["dark", "オープニング"], "2026-07-01")
    assert entry.lib_id == "LIB0001"
    assert (lib / "src1.png").exists()

    hit = search(lib, "dark")
    assert hit and hit.lib_id == "LIB0001"
    assert search(lib, "dark 存在しないタグ") is None


def test_search_prefers_less_used_then_newest(project, config):
    lib = config.path("library")
    a = make_test_image(project / "a.png", 100, 100)
    b = make_test_image(project / "b.png", 100, 100)
    e1 = add_to_library(lib, a, ["dark"], "2026-07-01")
    e2 = add_to_library(lib, b, ["dark"], "2026-07-02")

    # 同used_countなら最新追加優先
    assert search(lib, "dark").lib_id == e2.lib_id

    # used_countが増えたら少ない方を優先
    entries = load_index(lib)
    for e in entries:
        if e.lib_id == e2.lib_id:
            e.used_count = 3
    from hp.library import save_index

    save_index(lib, entries)
    assert search(lib, "dark").lib_id == e1.lib_id


def test_match_conforming_files(project, config):
    plan = Plan.model_validate(make_plan_dict())
    add_images(project, plan.video_id, [1, 2, 3])
    result = match_cuts(
        plan, config.path("inbox_images") / plan.video_id,
        config.path("library"), "2026-07-07",
    )
    assert result.is_fully_assembled
    assert result.new_image_count == 3
    assert not result.warnings


def test_match_nonconforming_assigned_by_mtime(project, config):
    plan = Plan.model_validate(make_plan_dict())
    img_dir = project / "inbox" / "images" / plan.video_id
    make_test_image(img_dir / "cut01.png")
    make_test_image(img_dir / "download (1).png")
    time.sleep(0.05)
    make_test_image(img_dir / "download (2).png")

    result = match_cuts(plan, img_dir, config.path("library"), "2026-07-07")
    assert result.is_fully_assembled
    assert any("命名規約" in w for w in result.warnings)
    by_no = {mc.cut.cut_no: mc for mc in result.cuts}
    assert by_no[2].image_path.name == "download (1).png"
    assert by_no[3].image_path.name == "download (2).png"


def test_match_lib_fallback(project, config):
    lib_img = make_test_image(project / "libsrc.png", 200, 200)
    add_to_library(config.path("library"), lib_img, ["dark", "オープニング"], "2026-07-01")

    d = make_plan_dict()
    d["cuts"][0]["image_source"] = "LIB"
    d["cuts"][0]["lib_query"] = "dark オープニング"
    d["cuts"][0]["image_prompt"] = ""
    plan = Plan.model_validate(d)
    add_images(project, plan.video_id, [2, 3])

    result = match_cuts(
        plan, config.path("inbox_images") / plan.video_id,
        config.path("library"), "2026-07-07",
    )
    assert result.is_fully_assembled
    assert result.lib_image_count == 1
    # used_countが更新される
    hit = load_index(config.path("library"))[0]
    assert hit.used_count == 1
    assert hit.last_used == "2026-07-07"


def test_match_reuse_prev_and_missing(project, config):
    plan = Plan.model_validate(make_plan_dict())
    add_images(project, plan.video_id, [1])  # cut02/03の画像なし

    result = match_cuts(
        plan, config.path("inbox_images") / plan.video_id,
        config.path("library"), "2026-07-07",
    )
    by_no = {mc.cut.cut_no: mc for mc in result.cuts}
    assert by_no[2].source == "reuse_prev"
    assert by_no[2].image_path == by_no[1].image_path
    assert result.is_fully_assembled  # 代替流用でレンダ可能


def test_match_all_missing_not_assembled(project, config):
    plan = Plan.model_validate(make_plan_dict())
    result = match_cuts(
        plan, config.path("inbox_images") / plan.video_id,
        config.path("library"), "2026-07-07",
    )
    assert not result.is_fully_assembled
    assert result.missing_cut_nos == [1, 2, 3]


def test_validate_dry_run_does_not_mark_used(project, config):
    lib_img = make_test_image(project / "libsrc.png", 200, 200)
    add_to_library(config.path("library"), lib_img, ["dark"], "2026-07-01")
    d = make_plan_dict()
    d["cuts"][0]["image_source"] = "LIB"
    d["cuts"][0]["lib_query"] = "dark"
    plan = Plan.model_validate(d)

    match_cuts(
        plan, config.path("inbox_images") / plan.video_id,
        config.path("library"), "2026-07-07", mark_used=False,
    )
    assert load_index(config.path("library"))[0].used_count == 0
