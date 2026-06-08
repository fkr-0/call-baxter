from cb_wordpress_plugin.parser import (
    build_slug_from_text,
    build_title_from_text,
    extract_hashtags,
    strip_emojis,
    strip_title_line_from_text,
    text_to_html,
)


def test_strip_emojis_keeps_plain_text() -> None:
    assert strip_emojis('🚀 Hello ✅ world') == 'Hello  world'


def test_extract_hashtags_preserves_order_and_uniqueness() -> None:
    text = '#blog hello #news (#blog) #release-candidate'
    assert extract_hashtags(text) == ['#blog', '#news', '#release-candidate']


def test_build_title_skips_leading_hashtags_and_emojis() -> None:
    text = '#blog #news 🚀 Launch day\nBody line'
    assert build_title_from_text(text) == 'Launch day'


def test_strip_title_line_from_text_removes_first_non_empty_line() -> None:
    text = '\n#blog Title line\nBody line\nSecond body line'
    assert strip_title_line_from_text(text) == 'Body line\nSecond body line'


def test_build_slug_transliterates_and_normalizes() -> None:
    text = '#blog Über Café déjà vu'
    assert build_slug_from_text(text) == 'uber-cafe-deja-vu'


def test_text_to_html_wraps_paragraphs_and_escapes_html() -> None:
    text = 'Line 1\nLine <2>\n\nSecond & third'
    assert text_to_html(text) == '<p>Line 1<br>Line &lt;2&gt;</p><p>Second &amp; third</p>'
