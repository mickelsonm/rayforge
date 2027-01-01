import logging
import warnings
from typing import TYPE_CHECKING, Optional
from xml.etree import ElementTree as ET

from raygeo.formats.svg import (
    filter_svg_by_color,
    filter_svg_by_layer,
    filter_svg_by_shape,
)
from raygeo.formats.svg.color import ColorAttr
from raygeo.geo.types import Rect

from ...core.vectorization_spec import LayerSource, PassthroughSpec, TraceSpec
from ..base_renderer import Renderer, RenderSpecification
from .svg_fallback import (
    SVG_LOAD_AVAILABLE,
    cairo_surface_to_vips,
    render_svg_to_cairo,
)
from .svgutil import layer_filter_ids

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import pyvips

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ...core.source_asset_segment import SourceAssetSegment
    from ...core.workpiece import RenderContext
    from ...image.structures import ImportResult


class SvgRenderer(Renderer):
    """Renders SVG data."""

    def compute_render_spec(
        self,
        segment: Optional["SourceAssetSegment"],
        target_size: tuple[int, int],
        source_context: "RenderContext",
    ) -> "RenderSpecification":
        """
        Calculates the render specification for an SVG source. This method
        populates the kwargs with `viewbox`, `visible_layer_ids` or `part_id`
        as needed.
        """
        kwargs = {}
        target_width, target_height = target_size

        # A segment is required for any special SVG handling.
        if segment:
            # Handle layer visibility. Color-layer segments use a color key
            # (e.g. "#ff0000") as their layer id, which does not correspond
            # to any top-level group, so the render is filtered by color
            # instead of by group membership.
            if segment.layer_id:
                spec = segment.import_spec.vectorization
                if (
                    isinstance(spec, PassthroughSpec)
                    and spec.layer_source == LayerSource.COLORS
                ):
                    kwargs["color_key"] = segment.layer_id
                    kwargs["color_attr"] = spec.color_attr
                else:
                    kwargs["visible_layer_ids"] = [segment.layer_id]

            # Parts of the same layer can overlap, so the render is also
            # narrowed down to the shape the part was imported from.
            if segment.import_part_id:
                kwargs["part_id"] = segment.import_part_id

            # Handle viewbox cropping for direct vector imports
            if segment.crop_window_px:
                # The upscale-then-crop logic of rasters does not apply to
                # vectors. Instead, we pass a `viewbox` to the renderer, but
                # ONLY if it's a direct vector import (PassthroughSpec). If
                # it's a TraceSpec, we must render the full SVG as a bitmap,
                # so we don't pass a viewbox.
                is_vector = not isinstance(
                    segment.import_spec.vectorization, TraceSpec
                )
                if is_vector:
                    kwargs["viewbox"] = segment.crop_window_px

        return RenderSpecification(
            width=target_width,
            height=target_height,
            data=source_context.data,
            kwargs=kwargs,
            # Vector renders from SVG are pre-masked by their nature;
            # applying a secondary mask based on potentially open-path
            # geometry is incorrect and would hide the content.
            apply_mask=False,
        )

    def render_preview_image(
        self,
        import_result: "ImportResult",
        target_width: int,
        target_height: int,
    ) -> pyvips.Image | None:
        """Renders the SVG source data at the target preview dimensions."""
        if not import_result.payload:
            return None

        source = import_result.payload.source
        # For previews, use the pre-trimmed data if available.
        data_to_render = source.base_render_data or source.original_data
        if not data_to_render:
            return None

        # Render in the frame the preview draws the vectors in, so the
        # background and the vector outlines share the same bounds.
        parse_result = import_result.parse_result
        viewbox = parse_result.document_bounds if parse_result else None
        return self.render_base_image(
            data=data_to_render,
            width=target_width,
            height=target_height,
            viewbox=viewbox,
        )

    def render_base_image(
        self,
        data: bytes,
        width: int,
        height: int,
        visible_layer_ids: list[str] | None = None,
        viewbox: Rect | None = None,
        **kwargs,
    ) -> pyvips.Image | None:
        """
        Renders raw SVG data to a pyvips Image by setting its pixel dimensions.
        Expects data to be pre-trimmed for content.
        Can optionally filter by layer IDs if 'visible_layer_ids' is passed.
        Can optionally keep a single shape if 'part_id' is passed.
        Can optionally override the viewBox if 'viewbox' is passed
        (x, y, w, h).
        """
        if not data:
            return None

        part_id = kwargs.pop("part_id", None)
        if part_id:
            return self._render_part(
                data,
                part_id,
                width=width,
                height=height,
                visible_layer_ids=visible_layer_ids,
                viewbox=viewbox,
                **kwargs,
            )

        try:
            svg_str = data.decode("utf-8", errors="replace")
            if visible_layer_ids:
                svg_str = filter_svg_by_layer(
                    svg_str, layer_filter_ids(visible_layer_ids)
                )
            elif kwargs.get("color_key"):
                svg_str = filter_svg_by_color(
                    svg_str,
                    kwargs["color_key"],
                    kwargs.get("color_attr") or ColorAttr.ANY,
                )

            # Modify SVG dimensions for the loader to render at target size
            root = ET.fromstring(svg_str)
            root.set("width", f"{width}px")
            root.set("height", f"{height}px")
            root.set("preserveAspectRatio", "none")

            # Allow overriding the viewBox (used for rendering split/cropped
            # vector segments)
            if viewbox:
                vb_x, vb_y, vb_w, vb_h = viewbox
                root.set("viewBox", f"{vb_x} {vb_y} {vb_w} {vb_h}")

            # This causes the content to stretch to fill the width/height
            # instead of scaling proportionally. This is REQUIRED for tracing
            # non-uniformly scaled objects correctly.
            root.set("style", "overflow: visible")

            return self._load_image(ET.tostring(root), width, height)
        except (pyvips.Error, ET.ParseError, ValueError, TypeError):
            return None

    def _render_part(
        self, data: bytes, part_id: str, **kwargs
    ) -> pyvips.Image | None:
        """
        Renders only the shape a part came from.

        Shape keys count the drawings of the whole document, so the shape
        is looked up before the layer or color filter hides any of them.
        """
        image = self.render_base_image(data, **kwargs)
        if not image:
            return None
        svg_str = data.decode("utf-8", errors="replace")
        part_str = filter_svg_by_shape(svg_str, part_id)
        if part_str == svg_str:
            return image
        part_image = self.render_base_image(part_str.encode("utf-8"), **kwargs)
        return self._lighter_pixels(part_image, image) if part_image else image

    @staticmethod
    def _load_image(
        svg_bytes: bytes, width: int, height: int
    ) -> pyvips.Image | None:
        """Rasterizes SVG data at its own pixel dimensions."""
        if SVG_LOAD_AVAILABLE:
            return pyvips.Image.svgload_buffer(svg_bytes)
        surface = render_svg_to_cairo(svg_bytes, width, height)
        return cairo_surface_to_vips(surface) if surface else None

    @staticmethod
    def _lighter_pixels(
        part_image: pyvips.Image, full_image: pyvips.Image
    ) -> pyvips.Image:
        """
        Takes each pixel from whichever image is lighter on white.

        This drops what other shapes add around a part, but keeps lighter
        shapes on top of it, such as white text on a black plate. It never
        makes a part darker, so a darker shape on top of it is dropped.
        """
        part_tone, full_tone = (
            image.flatten(background=255).colourspace("b-w")
            for image in (part_image, full_image)
        )
        return (full_tone > part_tone).ifthenelse(full_image, part_image)


SVG_RENDERER = SvgRenderer()
