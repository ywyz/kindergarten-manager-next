"""Admin page service-origin and one-time code UI contracts."""

from pathlib import Path

PAGE = (
    Path(__file__).resolve().parents[2]
    / "app"
    / "collaboration"
    / "admin_page.html"
)


def test_admin_page_identifies_the_issuing_service():
    text = PAGE.read_text(encoding="utf-8")
    assert 'id="service-origin"' in text
    assert "window.location.origin" in text
    assert "首次加入码和换机恢复码只在上面这个服务有效" in text
    assert "正式版与预览版连接不同的服务" in text
    assert 'id="copy-code-button"' in text
    assert "navigator.clipboard.writeText" in text
