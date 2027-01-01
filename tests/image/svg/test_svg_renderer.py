from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from raygeo.formats.svg.color import ColorAttr

from rayforge.core.doc import Doc
from rayforge.core.import_spec import ImportSpec
from rayforge.core.vectorization_spec import (
    LayerSource,
    PassthroughSpec,
    TraceSpec,
)
from rayforge.core.workpiece import WorkPiece
from rayforge.image.svg.importer import SvgImporter
from rayforge.image.svg.renderer import SvgRenderer
from rayforge.image.svg.svgutil import NO_LAYER_KEY


@pytest.fixture
def svg_renderer() -> SvgRenderer:
    """Provides an instance of the SvgRenderer for testing."""
    return SvgRenderer()


@pytest.fixture
def mock_render_context() -> MagicMock:
    """Provides a default mock render context."""
    mock_context = MagicMock(name="RenderContext")
    mock_context.data = b"<svg></svg>"
    return mock_context


# The quadrants (top left, top right, bottom left, bottom right) that the
# falling line "a" and the rising line "b" cross.
DIAGONALS = {
    "a": (True, False, False, True),
    "b": (False, True, True, False),
}


def import_parts(
    shapes: bytes, layer_source: LayerSource = LayerSource.LAYERS
) -> list[WorkPiece]:
    """Imports black outlined shapes that share one layer."""
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" '
        b'width="100mm" height="100mm" viewBox="0 0 100 100">'
        b'<g id="layer" fill="none" stroke="#000000">' + shapes + b"</g></svg>"
    )
    result = SvgImporter(svg, Path("parts.svg")).get_doc_items(
        ImportSpec(PassthroughSpec(layer_source=layer_source))
    )
    assert result is not None and result.payload is not None
    doc = Doc()
    doc.add_asset(result.payload.source)
    for item in result.payload.items:
        doc.add_child(item)
    return doc.all_workpieces


def rendered_pixels(part: WorkPiece) -> np.ndarray:
    """The BGRA pixels of the part's image at 100 x 100."""
    surface = part.render_to_pixels(100, 100)
    assert surface is not None
    return np.ndarray((100, 100, 4), np.uint8, surface.get_data())


def covered_quadrants(part: WorkPiece) -> tuple[bool, ...]:
    """Which quadrants of the part's rendered image are drawn on."""
    drawn = rendered_pixels(part)[..., 3] > 100
    corners = (slice(0, 40), slice(60, 100))
    return tuple(bool(drawn[y, x].any()) for y in corners for x in corners)


class TestSvgRenderer:
    def test_compute_spec_standard_render(
        self, svg_renderer, mock_render_context
    ):
        """
        Tests a standard vector render with no special attributes.
        The spec should be a simple passthrough.
        """
        mock_segment = MagicMock()
        mock_segment.import_part_id = None
        mock_segment.layer_id = None
        mock_segment.crop_window_px = None
        mock_segment.import_spec.vectorization = PassthroughSpec()

        spec = svg_renderer.compute_render_spec(
            mock_segment, (100, 50), mock_render_context
        )

        assert spec.width == 100
        assert spec.height == 50
        assert spec.data == mock_render_context.data
        assert spec.kwargs == {}
        assert spec.apply_mask is False

    def test_compute_spec_with_layer_visibility(
        self, svg_renderer, mock_render_context
    ):
        """
        Tests that when a layer_id is present, it's added to the kwargs
        for the renderer.
        """
        mock_segment = MagicMock()
        mock_segment.import_part_id = None
        mock_segment.layer_id = "layer_123"
        mock_segment.crop_window_px = None
        mock_segment.import_spec.vectorization = PassthroughSpec()

        spec = svg_renderer.compute_render_spec(
            mock_segment, (200, 150), mock_render_context
        )

        assert spec.kwargs == {"visible_layer_ids": ["layer_123"]}
        assert spec.apply_mask is False

    def test_compute_spec_color_layer_skips_filter(
        self, svg_renderer, mock_render_context
    ):
        """
        Color-layer segments carry a color key (e.g. '#ff0000') as their
        layer id. Instead of filtering by group, the render filters by
        color so the base image shows only that color's content.
        """
        mock_segment = MagicMock()
        mock_segment.import_part_id = None
        mock_segment.layer_id = "#ff0000"
        mock_segment.crop_window_px = None
        mock_segment.import_spec.vectorization = PassthroughSpec(
            layer_source=LayerSource.COLORS
        )

        spec = svg_renderer.compute_render_spec(
            mock_segment, (200, 150), mock_render_context
        )

        assert spec.kwargs == {
            "color_key": "#ff0000",
            "color_attr": ColorAttr.ANY,
        }
        assert spec.apply_mask is False

    def test_compute_spec_with_vector_crop_window(
        self, svg_renderer, mock_render_context
    ):
        """
        Tests that a crop_window_px with a PassthroughSpec results in a
        'viewbox' kwarg being added for vector cropping.
        """
        mock_segment = MagicMock()
        mock_segment.import_part_id = None
        mock_segment.layer_id = None
        mock_segment.crop_window_px = (10.0, 20.0, 30.0, 40.0)
        mock_segment.import_spec.vectorization = PassthroughSpec()

        spec = svg_renderer.compute_render_spec(
            mock_segment, (300, 400), mock_render_context
        )

        assert spec.kwargs == {"viewbox": (10.0, 20.0, 30.0, 40.0)}
        assert spec.apply_mask is False

    def test_compute_spec_with_trace_crop_window(
        self, svg_renderer, mock_render_context
    ):
        """
        Tests that a crop_window_px with a TraceSpec is IGNORED. The renderer
        should not add a 'viewbox' kwarg, because the full SVG needs to be
        rendered for tracing.
        """
        mock_segment = MagicMock()
        mock_segment.import_part_id = None
        mock_segment.layer_id = None
        mock_segment.crop_window_px = (10.0, 20.0, 30.0, 40.0)
        # Key difference: TraceSpec
        mock_segment.import_spec.vectorization = TraceSpec()

        spec = svg_renderer.compute_render_spec(
            mock_segment, (300, 400), mock_render_context
        )

        # The viewbox should NOT be present.
        assert spec.kwargs == {}
        # Since this is a trace, it is effectively a raster render, so the
        # mask should be applied. However, SvgRenderer always returns False.
        # This is an acceptable inconsistency for now, as the final switchover
        # might use a different renderer for the trace path.
        assert spec.apply_mask is False

    def test_render_base_image_filters_by_color(
        self, svg_renderer, mock_render_context
    ):
        """
        Color-layer renders exclude shapes of other colors from the base
        image.
        """
        svg = b"""
        <svg width="100mm" height="100mm" viewBox="0 0 100 100"
             xmlns="http://www.w3.org/2000/svg">
            <rect x="0" y="0" width="10" height="10" fill="#ff0000"/>
            <rect x="50" y="50" width="10" height="10" fill="#00ff00"/>
        </svg>
        """
        red = svg_renderer.render_base_image(
            svg, 100, 100, color_key="#ff0000", color_attr=ColorAttr.ANY
        )
        assert red is not None
        green = svg_renderer.render_base_image(
            svg, 100, 100, color_key="#00ff00", color_attr=ColorAttr.ANY
        )
        assert green is not None

        # Each render contains only its own color.
        def has_color(image, expected_rgb):
            arr = image.numpy()[..., :3].astype(int)
            r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
            er, eg, eb = expected_rgb
            match = (
                (abs(r - er) < 40) & (abs(g - eg) < 40) & (abs(b - eb) < 40)
            )
            return int(match.sum())

        assert has_color(red, (255, 0, 0)) > 0
        assert has_color(red, (0, 255, 0)) == 0
        assert has_color(green, (0, 255, 0)) > 0
        assert has_color(green, (255, 0, 0)) == 0

    @pytest.mark.parametrize("layer_source", list(LayerSource))
    def test_part_render_excludes_overlapping_shapes(self, layer_source):
        """A part shows only its own shape, not others crossing its box."""
        parts = import_parts(
            b"""
            <path id="a" d="M 0,0 L 40,40"/>
            <path id="b" d="M 0,40 L 40,0"/>
            """,
            layer_source,
        )

        for part in parts:
            assert covered_quadrants(part) == DIAGONALS[part.name]

    @pytest.mark.parametrize(
        "shapes",
        [
            b"""
            <defs><path id="a" d="M 0,0 L 40,40"/></defs>
            <use xlink:href="#a"/>
            <path id="b" d="M 0,40 L 40,0"/>
            """,
            b"""
            <defs>
              <g id="both">
                <path id="a" d="M 0,0 L 40,40"/>
                <path id="b" d="M 0,40 L 40,0"/>
              </g>
            </defs>
            <use xlink:href="#both"/>
            """,
        ],
        ids=["shape", "group"],
    )
    def test_part_render_excludes_overlapping_clones(self, shapes):
        """A clone counts as the shape it refers to."""
        parts = import_parts(shapes)

        assert len(parts) == 2
        for part in parts:
            assert covered_quadrants(part) == DIAGONALS[part.name]

    def test_part_render_isolates_an_overlapping_clone(self):
        """An original and its overlapping clone keep separate drawings."""
        parts = import_parts(
            b'<path id="a" d="M 0,0 L 40,40"/>'
            b'<use xlink:href="#a" transform="translate(5,0)"/>'
        )
        original, clone = parts
        assert original.source_segment is not None
        assert clone.source_segment is not None
        assert original.source_segment.import_part_id == "svg-shape-a"
        assert clone.source_segment.import_part_id == "svg-shape-a#1"

        original_px = rendered_pixels(original)
        assert original_px[12, 25].tolist() == [0, 0, 0, 0]
        assert original_px[25, 25].tolist() == [0, 0, 0, 255]

        clone_px = rendered_pixels(clone)
        assert clone_px[37, 25].tolist() == [0, 0, 0, 0]
        assert clone_px[25, 25].tolist() == [0, 0, 0, 255]

    def test_part_render_keeps_a_clip_that_uses_another_shape(self):
        """A shape that is not shown can still clip the part."""
        parts = import_parts(
            b"""
            <clipPath id="clip"><use xlink:href="#corner"/></clipPath>
            <rect id="corner" width="15" height="15"/>
            <path id="a" d="M 0,0 L 40,40" clip-path="url(#clip)"/>
            """
        )
        part = next(part for part in parts if part.name == "a")

        assert covered_quadrants(part) == (True, False, False, False)

    @pytest.mark.parametrize("tone", [255, 128])
    def test_part_render_keeps_lighter_shapes_on_top(self, tone):
        """White or gray text on a black plate lightens the plate there."""
        parts = import_parts(
            b"""
            <style>.text { fill: rgb(%d,%d,%d) }</style>
            <g stroke="none">
              <rect id="plate" width="40" height="40" fill="#000000"/>
              <rect id="text" class="text" x="10" y="10"
                    width="20" height="20"/>
            </g>
            """
            % (tone, tone, tone)
        )
        plate = next(part for part in parts if part.name == "plate")

        pixels = rendered_pixels(plate)

        assert pixels[5, 5].tolist() == [0, 0, 0, 255]
        assert pixels[50, 50].tolist() == [tone, tone, tone, 255]

    @pytest.mark.parametrize(
        ("part_name", "center"), [("back", 128), ("front", 0)]
    )
    def test_part_render_ignores_darker_shapes(self, part_name, center):
        """
        A darker shape on top does not darken a part, and a lighter shape
        behind a part does not lighten it.
        """
        parts = import_parts(
            b"""
            <g stroke="none">
              <rect id="back" width="40" height="40" fill="#808080"/>
              <rect id="front" x="10" y="10" width="20" height="20"
                    fill="#000000"/>
            </g>
            """
        )
        part = next(part for part in parts if part.name == part_name)

        pixels = rendered_pixels(part)

        assert pixels[50, 50].tolist() == [center, center, center, 255]

    def test_part_render_isolates_a_shape_without_id(self):
        """A shape without an id is named by its place in the drawing."""
        parts = import_parts(
            b'<path d="M 0,0 L 40,40"/><path d="M 0,40 L 40,0"/>'
        )

        assert sorted(covered_quadrants(part) for part in parts) == sorted(
            [DIAGONALS["a"], DIAGONALS["b"]]
        )

    @pytest.mark.parametrize("layer_source", list(LayerSource))
    @pytest.mark.parametrize(
        "first",
        [
            b'<path d="M 0,0 L 40,40"/>',
            b'<use xlink:href="#a" transform="translate(0,0)"/>',
        ],
        ids=["no-id", "clone"],
    )
    def test_part_render_isolates_shapes_of_a_later_layer(
        self, layer_source, first
    ):
        """Shape keys count the drawings of every layer of the file."""
        parts = import_parts(
            b"""
            <path id="a" d="M 0,0 L 40,40"/></g>
            <g id="first" fill="none" stroke="#ff0000">
              <path d="M 50,50 L 90,90"/>
            </g>
            <g id="second" fill="none" stroke="#0000ff">
            """
            + first
            + b'<path d="M 0,40 L 40,0"/>',
            layer_source,
        )
        by_id = {
            part.source_segment.import_part_id: part
            for part in parts
            if part.source_segment is not None
        }
        key = "svg-shape-a#1" if b"use" in first else "svg-shape-#1"

        assert covered_quadrants(by_id[key]) == DIAGONALS["a"]

    def test_render_base_image_keeps_the_ungrouped_layer(self, svg_renderer):
        """The ungrouped layer's key selects content outside every group."""
        svg = b"""
        <svg width="100mm" height="100mm" viewBox="0 0 100 100"
             xmlns="http://www.w3.org/2000/svg">
            <g id="layer"><rect x="10" y="10" width="20"
                               height="20" fill="#000000"/></g>
            <rect x="60" y="60" width="20" height="20" fill="#000000"/>
        </svg>
        """
        image = svg_renderer.render_base_image(
            svg, 100, 100, visible_layer_ids=[NO_LAYER_KEY]
        )

        assert image is not None
        alpha = image.numpy()[..., 3]
        assert alpha[20, 20] == 0
        assert alpha[70, 70] == 255

    @pytest.mark.parametrize(
        ("layer_source", "active_layer_ids"),
        [(LayerSource.LAYERS, ["l1"]), (LayerSource.COLORS, None)],
    )
    def test_preview_renders_the_import_frame(
        self, svg_renderer, layer_source, active_layer_ids
    ):
        """The background fills the same frame as the vector traces."""
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" '
            b'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            b'width="100mm" height="100mm" viewBox="0 0 100 100">'
            b'<g inkscape:groupmode="layer" id="l1" inkscape:label="Layer">'
            b'<rect x="30" y="40" width="20" height="10" fill="#000000"/>'
            b"</g></svg>"
        )
        result = SvgImporter(svg, Path("preview.svg")).get_doc_items(
            ImportSpec(
                PassthroughSpec(layer_source=layer_source),
                active_layer_ids=active_layer_ids,
            )
        )
        assert result is not None

        image = svg_renderer.render_preview_image(result, 150, 75)

        assert image is not None
        alpha = image.numpy()[..., 3]
        ys, xs = np.where(alpha > 10)
        assert xs.max() - xs.min() + 1 >= image.width - 1
        assert ys.max() - ys.min() + 1 >= image.height - 1
