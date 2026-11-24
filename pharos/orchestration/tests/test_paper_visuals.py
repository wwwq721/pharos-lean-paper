"""Paper-only styling, project overrides, and preserved mathematical markup."""

import re
import shutil
import subprocess

import pytest

from pharos.orchestration import render as R


def test_paper_overlay_preserves_body_math_and_existing_numbered_html(tmp_path):
    source = ('# 样稿\n\n<h2 id="sec:main">2.1 原编号</h2>\n\n'
              '**定理 2.1.1** 对 $x_i$，有 $x_i^2 \\ge 0$。\n\n'
              '$$\\sum_{i=0}^{n} x_i^2 \\ge 0.$$\n')
    plain = R.build_html(source)
    themed = R.build_html(source, stylesheet=R.paper_stylesheet(tmp_path))
    body = lambda value: re.search(r'<body[^>]*>(.*?)</body>', value, re.S).group(1)
    assert body(plain) == body(themed)
    assert '<body>' in plain and '<body class="pharos-paper">' in themed
    assert 'book-reference' not in plain and '视觉排版' not in plain
    assert '报告预览；未经正式论文验收。' in themed
    assert 'Linear Algebra Done Right' not in themed


def test_project_css_overrides_only_that_project(tmp_path):
    first, second = tmp_path / 'first', tmp_path / 'second'
    custom = first / 'style' / 'PAPER.css'
    custom.parent.mkdir(parents=True)
    custom.write_text('body.pharos-paper { font-size: 12pt; }', encoding='utf-8')
    selected = R.paper_stylesheet(first)
    assert selected == custom.resolve()
    assert R.paper_stylesheet(second) != selected
    html = R.build_html('# Test', stylesheet=selected)
    assert 'font-size: 12pt' in html and 'Linear Algebra Done Right' not in html


def test_style_cannot_escape_project_through_a_link(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    outside = tmp_path / 'outside' / 'PAPER.css'
    outside.parent.mkdir()
    outside.write_text('body { color: red; }', encoding='utf-8')
    custom = project / 'style' / 'PAPER.css'
    custom.parent.mkdir()
    try:
        custom.symlink_to(outside)
    except OSError as exc:
        if getattr(exc, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
            raise
        # Redirect the style directory when Windows disallows creating a file symlink.
        custom.parent.rmdir()
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', 'style', r'..\outside'],
                       cwd=project, check=True, stdout=subprocess.DEVNULL)
    assert custom.resolve(strict=True) == outside.resolve(strict=True)
    with pytest.raises(PermissionError, match='inside its data root'):
        R.paper_stylesheet(project)


def test_css_cannot_close_the_html_style_element(tmp_path):
    custom = tmp_path / 'custom.css'
    custom.write_text('</STYLE><script id="css-injection">bad()</script>', encoding='utf-8')
    html = R.build_html('# Test', stylesheet=custom)
    assert '<script id="css-injection">' not in html.split('</style>', 1)[1]
    assert r'<\/STYLE>' in html


def test_invalid_project_style_is_an_error_instead_of_a_silent_fallback(tmp_path):
    custom = tmp_path / 'style' / 'PAPER.css'
    custom.mkdir(parents=True)
    with pytest.raises(ValueError, match='stylesheet file'):
        R.paper_stylesheet(tmp_path)
