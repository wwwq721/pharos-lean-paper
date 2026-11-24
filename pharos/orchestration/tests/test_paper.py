"""Pure TeX helpers: assembly, engine diagnostics, and a bounded subprocess."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from pharos.orchestration import paper


def test_assembly_keeps_supplied_order_and_references_output_relative_files(tmp_path: Path):
    template = tmp_path / "template.tex"
    template.write_text("\\title{%%TITLE%%}\n\\begin{document}\n%%SECTIONS%%\n\\end{document}\n", encoding="utf-8")
    sections = tmp_path / "sections"
    sections.mkdir()
    main, intro = sections / "02-main.tex", sections / "01-intro.tex"
    main.write_text("main", encoding="utf-8")
    intro.write_text("intro", encoding="utf-8")
    output = tmp_path / "build" / "main.tex"

    assert paper.assemble_sections(template, [intro, main], "证明", output) == output

    text = output.read_text(encoding="utf-8")
    assert r"\title{证明}" in text
    assert text.index("../sections/01-intro.tex") < text.index("../sections/02-main.tex")
    assert text.count(r"\input{") == 2
    assert template.read_text(encoding="utf-8").count("%%SECTIONS%%") == 1


def test_assembly_preserves_template_comments_and_escapes_plain_title(tmp_path: Path):
    template = tmp_path / "template.tex"
    template.write_text("% build fills %%TITLE%% and %%SECTIONS%% here\n\\title{%%TITLE%%}\n%%SECTIONS%%\n", encoding="utf-8")
    output = tmp_path / "main.tex"
    paper.assemble_sections(template, [], "F_2 & 50%", output)
    text = output.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "% build fills %%TITLE%% and %%SECTIONS%% here"
    assert r"\title{F\_2 \& 50\%}" in text
    assert text.endswith("\n\n")


def test_assembly_handles_spaces_and_chinese_paths(tmp_path: Path):
    directory = tmp_path / "章节 文件"
    directory.mkdir()
    section = directory / "第一 节.tex"
    section.write_text("body", encoding="utf-8")
    template = tmp_path / "template.tex"
    template.write_text("%%SECTIONS%%", encoding="utf-8")
    output = tmp_path / "main.tex"
    paper.assemble_sections(template, [section], "标题", output)
    assert output.read_text(encoding="utf-8") == r"\input{\detokenize{章节 文件/第一 节.tex}}"


def test_missing_section_does_not_replace_existing_output(tmp_path: Path):
    template, output = tmp_path / "template.tex", tmp_path / "main.tex"
    template.write_text("%%SECTIONS%%", encoding="utf-8")
    output.write_text("keep existing output", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        paper.assemble_sections(template, [tmp_path / "missing.tex"], "Title", output)
    assert output.read_text(encoding="utf-8") == "keep existing output"


def test_output_cannot_overwrite_a_section(tmp_path: Path):
    template, section = tmp_path / "template.tex", tmp_path / "section.tex"
    template.write_text("%%SECTIONS%%", encoding="utf-8")
    section.write_text("keep this section", encoding="utf-8")
    with pytest.raises(ValueError, match="overwrite a section"):
        paper.assemble_sections(template, [section], "Title", section)
    assert section.read_text(encoding="utf-8") == "keep this section"


def test_unsafe_tex_filename_is_rejected_before_output_changes(tmp_path: Path):
    template, section = tmp_path / "template.tex", tmp_path / "bad%name.tex"
    template.write_text("%%SECTIONS%%", encoding="utf-8")
    section.write_text("body", encoding="utf-8")
    output = tmp_path / "main.tex"
    with pytest.raises(ValueError, match="represented safely"):
        paper.assemble_sections(template, [section], "Title", output)
    assert not output.exists()


def test_lint_finds_quad_typos_and_ignores_commands_comments_and_words(tmp_path: Path):
    section = tmp_path / "section.tex"
    section.write_text("$x=1,\\qquad y=2$\n$x=1,qquad y=2$\n% qquad in a comment\na quadratic form\n", encoding="utf-8")
    assert paper.lint_section(section) == ["2: $x=1,qquad y=2$"]


def test_engine_override_must_resolve(monkeypatch, tmp_path: Path):
    selected = str(tmp_path / "pdflatex.exe")
    monkeypatch.setenv("PHAROS_TEX_ENGINE", selected)
    monkeypatch.setattr(paper.shutil, "which", lambda value: selected if value == selected else None)
    assert paper.tex_engine() == selected
    monkeypatch.setattr(paper.shutil, "which", lambda value: None)
    assert paper.tex_engine() is None


def test_engine_search_uses_resolved_path(monkeypatch):
    monkeypatch.delenv("PHAROS_TEX_ENGINE", raising=False)
    monkeypatch.setattr(paper.shutil, "which", lambda value: "/tools/tectonic" if value == "tectonic" else None)
    assert paper.tex_engine() == "/tools/tectonic"


def test_compile_captures_failure_diagnostics_from_real_subprocess(tmp_path: Path):
    script = tmp_path / "fake_engine.py"
    script.write_text("print('boom line 1')\nprint('! Undefined control sequence.')\nraise SystemExit(1)\n", encoding="utf-8")
    error = paper.tex_compile(sys.executable, tmp_path, script.name)
    assert error and "Undefined control sequence" in error
    script.write_text("raise SystemExit(0)\n", encoding="utf-8")
    assert paper.tex_compile(sys.executable, tmp_path, script.name) is None


def test_compile_timeout_terminates_a_real_slow_engine(tmp_path: Path):
    script = tmp_path / "slow_engine.py"
    script.write_text("import time\nprint('still compiling', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    started = time.monotonic()
    error = paper.tex_compile(sys.executable, tmp_path, script.name, timeout=0.1)
    assert error and "timed out" in error
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("engine", ["pdflatex.exe", "lualatex.exe", "xelatex.exe"])
def test_latex_engines_use_two_passes_with_a_shared_deadline(monkeypatch, tmp_path: Path, engine):
    calls = []
    def compile_once(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(paper.subprocess, "run", compile_once)
    assert paper.tex_compile(engine, tmp_path, "main.tex", timeout=3) is None
    assert len(calls) == 2
    assert "-no-shell-escape" in calls[0][0]
    assert 0 < calls[1][1]["timeout"] <= calls[0][1]["timeout"] <= 3


def test_engine_prefers_xelatex_when_available(monkeypatch):
    monkeypatch.delenv("PHAROS_TEX_ENGINE", raising=False)
    monkeypatch.setattr(paper.shutil, "which", lambda value: "/tools/" + value)
    assert paper.tex_engine() == "/tools/xelatex"


def test_miktex_compilation_disables_implicit_package_installation(monkeypatch, tmp_path):
    calls = []
    def compile_once(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(paper.subprocess, "run", compile_once)
    assert paper.tex_compile("C:/MiKTeX/bin/lualatex.exe", tmp_path, "main.tex") is None
    assert "--disable-installer" in calls[0]


def test_missing_engine_returns_actionable_diagnostic(tmp_path: Path):
    error = paper.tex_compile(str(tmp_path / "missing-engine"), tmp_path, "main.tex")
    assert error and "Could not execute TeX engine" in error


@pytest.mark.parametrize('engine', ['lualatex.exe', 'tectonic.exe', 'custom-wrapper.exe'])
def test_isolated_job_preserves_native_source_lookup_and_custom_wrapper_arguments(tmp_path, monkeypatch, engine):
    import os

    source, job = tmp_path / 'source', tmp_path / 'isolated job'
    source.mkdir()
    job.mkdir()
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(paper.subprocess, 'run', run)
    assert paper.tex_compile(engine, job, 'main.tex', source_directory=source) is None
    argv, options = calls[-1]
    if engine == 'custom-wrapper.exe':
        assert options['cwd'] == str(job) and argv == [engine, 'main.tex']
        assert str(source) in options['env']['TEXINPUTS'].split(os.pathsep)
    else:
        assert options['cwd'] == str(source)
        if engine == 'lualatex.exe':
            assert '-output-directory=' + str(job) in argv
        else:
            assert argv == [engine, '--outdir', str(job), 'main.tex']



def test_lean_blueprint_output_uses_dedicated_print_path_and_preserves_protection(tmp_path):
    from pharos.orchestration.paper_delivery import _paper_output
    class Scope:
        root=tmp_path
        def _inside(self,path):
            result=(self.root/path).resolve()
            if not result.is_relative_to(self.root): raise ValueError('escape')
            return result
        def _writable(self,path): return path
    service=Scope();source=tmp_path/'lean/blueprint/src/content.tex'
    assert _paper_output(service,source,None)==tmp_path/'lean/blueprint/print/content.pdf'
    with pytest.raises(PermissionError): _paper_output(service,source,'lean/blueprint/src/other.pdf')
    with pytest.raises(PermissionError): _paper_output(service,source,'lean/blueprint/print/formal/file.pdf')
    with pytest.raises(ValueError): _paper_output(service,source,'../outside.pdf')



def test_real_recorder_list_rejects_original_and_unregistered_inputs(tmp_path):
    from pharos.orchestration.paper_delivery import _audit_tex_inputs
    data=tmp_path/'data';data.mkdir();staged=tmp_path/'staged';staged.mkdir();output=tmp_path/'output';output.mkdir()
    entry=staged/'print.tex';entry.write_text('source',encoding='utf-8')
    fls=output/'print.fls'
    original=data/'original.tex';original.write_text('original',encoding='utf-8')
    fls.write_text('INPUT '+str(original)+'\n',encoding='utf-8')
    with pytest.raises(ValueError,match='original data root'):
        _audit_tex_inputs(data,staged,output,entry,sys.executable,expected_files={})
    fls.write_text('INPUT '+str(entry)+'\n',encoding='utf-8')
    with pytest.raises(ValueError,match='unregistered or changed staged'):
        _audit_tex_inputs(data,staged,output,entry,sys.executable,expected_files={})
