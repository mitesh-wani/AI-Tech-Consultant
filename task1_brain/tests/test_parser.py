# Why: verifies breadcrumb extraction, markdown headings, absolute image URLs, and icon filtering.

from pathlib import Path

from app.parser import parse_html

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_article_fixture() -> None:
    url = "https://support.brilliantdirectories.com/support/solutions/articles/12000000238-recommended-image-sizes"
    html = (FIXTURES / "article_sample.html").read_text(encoding="utf-8")

    parsed = parse_html(url, html)

    assert parsed.kind == "article"
    assert parsed.title == "Recommended Image Sizes"
    assert parsed.breadcrumb == [
        "Section: Developer Hub",
        "Image Settings",
        "Recommended Image Sizes",
    ]
    assert "# Recommended Image Sizes" in parsed.body_markdown
    assert "## Homepage Background Images" in parsed.body_markdown
    assert "- Width: 1400px" in parsed.body_markdown
    assert "Logo | 300x100" in parsed.body_markdown
    assert "Site Navigation" not in parsed.body_markdown
    assert "ignore me" not in parsed.body_markdown

    assert len(parsed.images) == 1
    assert parsed.images[0].src == "https://support.brilliantdirectories.com/assets/uploads/hero-guide.png"
    assert parsed.images[0].alt == "Hero guide"
    assert parsed.images[0].position == 0


def test_parse_category_fixture() -> None:
    url = "https://support.brilliantdirectories.com/support/solutions/12000001358"
    html = (FIXTURES / "category_sample.html").read_text(encoding="utf-8")

    parsed = parse_html(url, html)

    assert parsed.kind == "category"
    assert parsed.title == "Get Started Here"
    assert parsed.breadcrumb == ["Get Started Here"]
    assert parsed.body_markdown == ""
    assert parsed.images == []
