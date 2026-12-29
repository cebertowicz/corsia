"""DCOL-FR13.4/13.7: numbered region marks drawn onto an image, locally."""

from __future__ import annotations

import io
import math
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from itertools import combinations

import pytest
from PIL import Image

from doceditor.badge_tone import badge_fill, contrast
from doceditor.image_markup import MAX_RENDER_SIDE, TAG_GAP, TAG_RADIUS, Mark, Region, _rgb, gutter_tags, place_tag, place_tags, render_marked_image
from doceditor.image_regions import AGENT_COLORS


def _png(width: int, height: int, color=(240, 240, 240)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, format="PNG")
    return out.getvalue()


def _inside(cx: float, cy: float, r: float, width: int, height: int) -> bool:
    return r <= cx <= width - r and r <= cy <= height - r


def test_tag_sits_outside_the_boxs_top_left_corner_when_there_is_room():
    cx, cy, side = place_tag(Region(0.5, 0.5, 0.2, 0.2), 1000, 1000, radius=10, gap=3)

    assert side == "up-left"
    assert cx + 10 <= 500  # wholly left of the box's left edge
    assert cy + 10 <= 500  # and wholly above its top edge


def test_tag_goes_left_of_the_corner_when_the_top_is_clipped():
    cx, cy, side = place_tag(Region(0.5, 0.0, 0.2, 0.2), 1000, 1000, radius=10, gap=3)

    assert side == "left"
    assert cx + 10 <= 500
    assert _inside(cx, cy, 10, 1000, 1000)


def test_tag_goes_above_when_the_left_is_clipped():
    cx, cy, side = place_tag(Region(0.005, 0.5, 0.2, 0.2), 1000, 1000, radius=10, gap=3)

    assert side == "above"
    assert cy + 10 <= 500  # wholly above the box's top edge
    assert _inside(cx, cy, 10, 1000, 1000)


def test_tag_goes_right_when_left_and_above_are_clipped():
    cx, cy, side = place_tag(Region(0.0, 0.0, 0.3, 0.2), 1000, 1000, radius=10, gap=3)

    assert side == "right"
    assert cx - 10 >= 300  # wholly right of the box's right edge
    assert _inside(cx, cy, 10, 1000, 1000)


def test_tag_moves_inside_the_corner_only_when_every_outside_spot_is_clipped():
    # A box hugging the left, top and right edges leaves no room outside it.
    cx, cy, side = place_tag(Region(0.0, 0.0, 1.0, 0.5), 1000, 1000, radius=10, gap=3)

    assert side == "inside"
    assert 0 + 10 <= cx <= 0 + 10 + 3 + 1
    assert 0 + 10 <= cy <= 0 + 10 + 3 + 1
    assert _inside(cx, cy, 10, 1000, 1000)


def test_a_point_keeps_its_tag_up_and_left_unless_clipped():
    _, _, side = place_tag(Region(0.5, 0.5), 1000, 1000, radius=10, gap=3)
    assert side == "up-left"

    cx, cy, side = place_tag(Region(0.001, 0.5), 1000, 1000, radius=10, gap=3)
    assert side == "up-right"
    assert _inside(cx, cy, 10, 1000, 1000)

    cx, cy, side = place_tag(Region(0.5, 0.001), 1000, 1000, radius=10, gap=3)
    assert side == "down-right"
    assert _inside(cx, cy, 10, 1000, 1000)


def test_tags_on_close_neighbours_do_not_overlap():
    # Points on adjacent buttons of a screenshot, a box beside them; each tag keeps clear of the earlier ones.
    regions = [Region(0.50, 0.50), Region(0.51, 0.50), Region(0.50, 0.51), Region(0.47, 0.49, 0.02, 0.02)]
    tags = place_tags(regions, 1000, 1000, radius=10, gap=3)

    assert [side for _, _, side in tags][:2] == ["up-left", "up-right"]
    for (ax, ay, _), (bx, by, _) in combinations(tags, 2):
        assert math.hypot(ax - bx, ay - by) >= 2 * (10 + 2)


def _covers(tag: tuple[float, float, str], region: Region, radius: float, dot: float) -> bool:
    cx, cy, _ = tag
    r = radius + 2
    if region.is_point:
        return math.hypot(cx - region.x * 1000, cy - region.y * 1000) < r + dot
    nx = min(max(cx, region.x * 1000), (region.x + region.w) * 1000)
    ny = min(max(cy, region.y * 1000), (region.y + region.h) * 1000)
    return math.hypot(cx - nx, cy - ny) < r


@pytest.mark.parametrize("regions", [
    # A point whose first spot lands on a later point's dot.
    [Region(0.5, 0.5), Region(0.514, 0.486)],
    # A box whose left spot sits on a neighbour's box edge.
    [Region(0.4, 0.4, 0.1, 0.1), Region(0.3, 0.35, 0.087, 0.1)],
], ids=["dot", "box"])
def test_a_tag_keeps_off_other_comments_marks(regions):
    tags = place_tags(regions, 1000, 1000, radius=10, gap=3, dot=8)

    for i, tag in enumerate(tags):
        for j, region in enumerate(regions):
            assert i == j or not _covers(tag, region, 10, 8), f"tag {i + 1} on mark {j + 1}"


def test_a_crowded_tag_still_takes_a_spot_on_the_image():
    # With every outside spot taken, a tag overlaps rather than leaving the image.
    tags = place_tags([Region(0.0, 0.0, 1.0, 0.5)] * 2, 1000, 1000, radius=10, gap=3)

    assert [side for _, _, side in tags] == ["inside", "inside"]


def test_render_draws_the_tag_outside_the_box_and_leaves_the_corner_clear():
    data = _png(800, 600)
    png = render_marked_image(data, [Mark(1, Region(0.5, 0.5, 0.25, 0.25), "#ef4444")])
    img = Image.open(io.BytesIO(png)).convert("RGB")

    radius, gap = TAG_RADIUS, TAG_GAP
    assert img.size == (800, 600)
    cx, cy, side = place_tag(Region(0.5, 0.5, 0.25, 0.25), 800, 600, radius=radius, gap=gap)
    assert side == "up-left"
    # The translucent badge stays by the box, leaving its corner clear.
    r, g, b = img.getpixel((round(cx) - radius + 3, round(cy)))
    assert r > 200 and g < 160 and b < 160
    assert img.getpixel((412, 312)) == (240, 240, 240)


def test_badge_digit_reads_over_the_disc_on_black_and_white_for_every_agent_color():
    ink = (17, 17, 17)
    for color in AGENT_COLORS:
        fill = badge_fill(_rgb(color))
        for backdrop in (0, 255):
            shown = [c * 0.8 + backdrop * 0.2 for c in fill]
            assert contrast(ink, shown) >= 4.5, (color, fill, backdrop)


def test_badge_fill_leaves_a_colour_that_already_reads_and_lightens_one_that_does_not():
    assert badge_fill(_rgb("#22c55e")) == (34, 197, 94)
    assert badge_fill(_rgb("#8b5cf6")) != (139, 92, 246)
    assert badge_fill(_rgb("#8b5cf6"))[0] > 139


def test_render_draws_the_disc_in_the_stepped_fill_so_its_digit_reads_on_black():
    png = render_marked_image(_png(800, 600, (0, 0, 0)), [Mark(1, Region(0.5, 0.5, 0.25, 0.25), "#8b5cf6")])
    img = Image.open(io.BytesIO(png)).convert("RGB")
    cx, cy, _side = place_tag(Region(0.5, 0.5, 0.25, 0.25), 800, 600, radius=TAG_RADIUS, gap=TAG_GAP)
    disc = img.getpixel((round(cx) - TAG_RADIUS + 3, round(cy)))
    assert contrast((17, 17, 17), disc) >= 4.5


def test_render_caps_the_longest_side():
    png = render_marked_image(_png(4000, 1000), [Mark(1, Region(0.1, 0.1, 0.1, 0.1))])
    img = Image.open(io.BytesIO(png))

    assert max(img.size) == MAX_RENDER_SIDE
    assert img.format == "PNG"


def test_render_decodes_only_in_a_shared_decode_slot(monkeypatch):
    """The decode budget is a per-slot share, so a render waits while every slot is busy.

    ``draft`` waits too: for a HEIC it decodes the preview the file carries.
    """
    from core import image_resize
    from infra.config import MAX_CONCURRENT_IMAGE_NORMALIZATIONS

    drafted = []
    monkeypatch.setattr(Image.Image, "draft", lambda self, mode, size: drafted.append(size))

    held = 0
    try:
        for _slot in range(MAX_CONCURRENT_IMAGE_NORMALIZATIONS):
            assert image_resize.decode_slot().acquire(timeout=5)
            held += 1
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(render_marked_image, _png(200, 100), [Mark(1, Region(0.1, 0.1, 0.2, 0.2))])
            with pytest.raises(FutureTimeout):
                future.result(timeout=0.3)
            drafted_while_waiting = list(drafted)
            image_resize.decode_slot().release()
            held -= 1
            assert Image.open(io.BytesIO(future.result(timeout=5))).format == "PNG"
        assert drafted_while_waiting == []
        assert drafted == [(MAX_RENDER_SIDE, MAX_RENDER_SIDE)]
    finally:
        for _slot in range(held):
            image_resize.decode_slot().release()
