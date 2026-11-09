import io
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from doc2md.converter import MAX_EDGE, Renderer, SourceFormatError, convert


FIXTURES = Path(__file__).with_name("fixtures")


def test_rich_pptx_golden(tmp_path):
    result = convert(
        str(FIXTURES / "rich.pptx"),
        assets_dir=str(tmp_path / "assets"),
        link_prefix="../../../assets/2026/08/job/file",
    )
    assert "<!-- Slide 1 -->" in result["markdown"]
    assert len(result["assets"]) == 1
    assert result["assets"][0]["pixels"] == [400, 200]
    assert "../../../assets/2026/08/job/file/0.png" in result["markdown"]
    assert result["warnings"] == []


def test_searchable_pdf_uses_anydoc_markdown(text_pdf):
    result = convert(str(text_pdf))

    assert "Operation PDF source text" in result["markdown"]
    assert result["assets"] == []
    assert result["warnings"] == []


def test_rejects_file_whose_content_does_not_match_pdf_extension(tmp_path):
    source = tmp_path / "fake.pdf"
    source.write_text("not a pdf", encoding="utf-8")
    with pytest.raises(SourceFormatError, match="does not match"):
        convert(str(source))


def test_csv_requires_utf8_text(tmp_path):
    source = tmp_path / "binary.csv"
    source.write_bytes(b"a,b\n\x00\xff")
    with pytest.raises(SourceFormatError, match="NUL"):
        convert(str(source))


def inline(text="", **values):
    return NS(kind=values.pop("kind", "text"), text=text, style=values.pop("style", None),
              target=values.pop("target", None), note_id=values.pop("note_id", None), **values)


def paragraph(text):
    return NS(kind="paragraph", content=[inline(text)])


def test_renderer_link_targets_merge_empty_runs_and_drop_anchors():
    url = "https://example.com/kpi"
    content = [inline(target=NS(kind="external", value=url)) for _ in range(5)]
    content += [inline(" then "), inline("slide 2", target=NS(kind="anchor", value="slide2"))]
    assert Renderer(None, "assets").inlines(content) == f"[{url}]({url}) then slide 2"


def test_renderer_reads_nested_link_text_and_preserves_formatting():
    url = "https://example.com/kpi"
    content = [
        inline(kind="link", target=NS(kind="external", value=url),
               content=[inline("KPI", style=NS(bold=True))]),
        inline(kind="link", target=NS(kind="external", value=url), content=[inline(" report")]),
    ]
    assert Renderer(None, "assets").inlines(content) == f"[**KPI** report]({url})"


def test_renderer_flushes_links_at_boundaries_and_at_end():
    renderer = Renderer(None, "assets")
    first, second = "https://example.com/first", "https://example.com/second"
    content = [
        inline("old", target=first),
        inline("new", target=NS(kind="external", value=second)),
        inline(kind="image", alt="plot", source=NS(url="https://example.com/plot.png")),
        inline("again", target=first),
        inline(note_id="note"),
        inline("end", target=first),
    ]
    assert renderer.inlines(content) == (
        f"[old]({first})[new]({second})![plot](https://example.com/plot.png)"
        f"[again]({first})[^note][end]({first})"
    )


def test_renderer_does_not_merge_links_across_plain_text():
    url = "https://example.com/kpi"
    content = [inline("A", target=url), inline(" and "), inline("B", target=url)]
    assert Renderer(None, "assets").inlines(content) == f"[A]({url}) and [B]({url})"


def test_linked_pptx_preserves_urls_labels_and_drops_slide_links(linked_pptx):
    result = convert(str(linked_pptx))
    markdown = result["markdown"]
    url = "https://example.com/kpi"
    assert markdown.count(f"[Open KPI report data now]({url})") == 1
    assert markdown.count(f"]({url})") == 2
    assert f"[**KPI** report]({url})" in markdown
    assert "slide 1" in markdown
    assert "[slide 1]" not in markdown
    assert "object at 0x" not in markdown
    assert result["warnings"] == []


def test_renderer_covers_core_blocks_emphasis_and_unknown_fallback():
    renderer = Renderer(None, "assets")
    styled = NS(code=False, strikethrough=True, bold=True, italic=True)
    blocks = [
        NS(kind="heading", level=2, content=[inline("Title")]),
        NS(kind="paragraph", content=[inline("important", style=styled), inline(" link", target="https://example.com")]),
        NS(kind="block_quote", blocks=[paragraph("quoted")]),
        NS(kind="code", lang="python", text="print('x')"),
        NS(kind="thematic_break"),
        NS(kind="future-block", content=[inline("preserved")], blocks=None, text=None),
    ]

    markdown = "\n".join(renderer.render(blocks))

    assert "<!-- Slide 1 -->" in markdown
    assert "## Title" in markdown
    assert "***~~important~~***" in markdown
    assert "[ link](https://example.com)" in markdown
    assert "> quoted" in markdown
    assert "```python" in markdown
    assert "\n---\n" in markdown
    assert "preserved" in markdown
    assert "未處理的 block kind" in renderer.warnings[0]


def test_renderer_handles_nested_ordered_and_task_lists():
    nested = NS(
        kind="list",
        list=NS(marker="decimal", start=3, items=[NS(checked=None, blocks=[paragraph("nested")])]),
    )
    top = NS(
        marker="bullet",
        start=1,
        items=[
            NS(checked=None, blocks=[paragraph("top"), nested]),
            NS(checked=True, blocks=[paragraph("done")]),
        ],
    )

    lines = Renderer(None, "assets")._render_list(top, 0)

    assert "- top" in lines
    assert "  3. nested" in lines
    assert "- [x] done" in lines


def test_renderer_handles_tables_with_and_without_headers_and_warns_on_spans():
    def cell(text, *, span=1):
        value = NS(blocks=[paragraph(text)], row_span=span, col_span=1)
        return NS(kind="origin", cell=value)

    renderer = Renderer(None, "assets")
    with_header = NS(grid=[[cell("Name", span=2), cell("Value")], [cell("A"), cell("B")]], header_rows=1)
    without_header = NS(grid=[[cell("A"), cell("B")]], header_rows=0)

    header_lines = renderer._render_table(with_header)
    body_lines = renderer._render_table(without_header)

    assert header_lines[:2] == ["| Name | Value |", "| --- | --- |"]
    assert body_lines[:3] == ["|   |   |", "| --- | --- |", "| A | B |"]
    assert any("合併儲存格" in warning for warning in renderer.warnings)


def test_renderer_preserves_notes_and_missing_image_alt_text():
    renderer = Renderer(None, "assets")
    image = NS(kind="image", alt="diagram", source=NS(kind="asset", asset_id=99), note_id=None,
               text="", style=None, target=None)
    assert renderer.inlines([image]) == "diagram"
    notes = renderer.render_notes(NS(notes=[NS(id="n1", blocks=[paragraph("note body")])]))
    assert "[^n1]: note body" in notes
    assert any("無對應 asset" in warning for warning in renderer.warnings)


def test_renderer_shrinks_large_model_readable_asset(tmp_path):
    buffer = io.BytesIO()
    Image.new("RGB", (MAX_EDGE + 500, 1000), color="red").save(buffer, "PNG")
    asset = NS(id=7, data=buffer.getvalue(), media_type="image/png", origin_part="slide1")
    renderer = Renderer(str(tmp_path), "assets")

    renderer.dump_assets(NS(assets=[asset]))

    written = renderer.assets_written[0]
    assert max(written["pixels"]) == MAX_EDGE
    assert (tmp_path / written["file"]).is_file()
