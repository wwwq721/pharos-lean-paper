"""Discover optional local implementations without making them service import dependencies."""
from importlib import import_module
import os
import subprocess
import sys

from pharos.release_runtime import module_specs
from pharos.resources import PROGRAM, route_files

TOOL_REQUIRES = {
    'search_arxiv_theorems': 'literature_search',
    'gm_add': 'exploration_notes', 'gm_get': 'exploration_notes', 'gm_search': 'exploration_notes',
    'fact_revoke': 'fact_store',
    'fact_get': 'knowledge_query', 'fact_search': 'knowledge_query', 'fact_evidence': 'knowledge_query',
    'knowledge_catalog': 'knowledge_query', 'relation_get': 'knowledge_query', 'relation_list': 'knowledge_query',
    'lean_check': 'lean_execution', 'lean_statement': 'lean_execution',
    'fact_submit': 'mathematical_review', 'lean_review': 'mathematical_review',
    'review_complete': 'mathematical_review', 'paper_accept': 'paper_acceptance', 'paper_deliver': 'paper_delivery',
}

PDF_COMPONENTS = {'.md': 'markdown_pdf', '.tex': 'tex_pdf'}


class DependencyUnavailable(ValueError):
    """An authorized operation lacks an enabled implementation or dependency."""


class Components:
    def __init__(self):
        specs = module_specs()
        owners = {filename: owner for owner, spec in specs.items() for filename in spec['files']}
        names = set(TOOL_REQUIRES.values()) | set(PDF_COMPONENTS.values()) | {
            'paper_delivery', 'model_api', 'blueprint', 'lean_correspondence'}
        self.status = {name: {'available': False, 'reason': 'Not registered in the loaded release'}
                       for name in sorted(names)}
        dependencies = {}
        for owner, spec in specs.items():
            for name, probe in spec.get('discovery', {}).items():
                dependencies[name] = probe.get('depends_on', [])
                try:
                    for module in probe.get('imports', spec['imports']):
                        import_module(module)
                    for filename in probe.get('files', []):
                        path = PROGRAM / filename
                        provider = owners.get(filename)
                        if (provider is None or provider != owner and provider not in spec['requires']
                                or path.resolve() != path or not path.is_file()):
                            raise ValueError('Missing registered dependency of ' + owner + ': ' + filename)
                    for selector in probe.get('routes', []):
                        group, route = selector.split('/')
                        route_files(group, route, specs=specs)
                except (ImportError, OSError, ValueError) as exc:
                    self.status[name] = {'available': False, 'reason': str(exc)}
                else:
                    self.status[name] = {'available': True}
        for name, requires in dependencies.items():
            for other in requires:
                if not self.available(other):
                    self.status[name] = {'available': False, 'reason': f'{other}: ' + self.status[other]['reason']}
                    break
        parser = (self._native_parser_status() if self.available('blueprint')
                  else {'available': False, 'reason': 'Blueprint is unavailable'})
        self.status['blueprint_parser'] = {**parser, 'diagnostic_only': True}

    @staticmethod
    def _native_parser_status():
        python = os.environ.get('PHAROS_BLUEPRINT_PYTHON', sys.executable)
        probe = ("from importlib.metadata import version; "
                 "assert version('leanblueprint')=='0.0.20'; "
                 "assert version('plasTeX')=='3.1'; "
                 "assert version('plastexdepgraph')=='0.0.5'; "
                 "import leanblueprint.Packages.blueprint")
        try:
            result = subprocess.run([python, '-c', probe], capture_output=True, timeout=5)
            if result.returncode:
                return {'available': False, 'reason': 'Pinned native Blueprint parser unavailable'}
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {'available': False, 'reason': 'Native Blueprint parser unavailable: ' + str(exc)}
        return {'available': True, 'python': python}

    def available(self, name):
        return self.status.get(name, {}).get('available', False)

    def supports(self, tool):
        if tool == 'paper_build':
            return self.available('paper_delivery') and self.available('blueprint') and self.available('blueprint_parser') and self.available('tex_pdf')
        if tool in {'blueprint_document_get', 'blueprint_source_write', 'blueprint_bind_fact'}:
            return self.available('blueprint') and self.available('blueprint_parser')
        if tool in {'blueprint_document_create', 'blueprint_sources_configure'}:
            return self.available('blueprint')
        if tool == 'blueprint_check':
            return self.available('blueprint') and self.available('blueprint_parser') and self.available('lean_execution')
        if tool == 'lean_review':
            return (self.available('blueprint') and self.available('blueprint_parser')
                    and self.available('mathematical_review') and self.available('lean_correspondence'))
        if tool in {'fact_submit', 'review_complete'}:
            return self.available('fact_store') and self.available('mathematical_review')
        component = TOOL_REQUIRES.get(tool)
        return component is None or self.available(component)

    def describe(self, definition):
        name = definition['name']
        if name == 'paper_build':
            definition['description'] += ' Blueprint paper sources are TeX entries or registered JSON manifests.'
        if name in {'task_create', 'task_continue'}:
            executor = definition['parameters']['properties']['executor']
            selector = next((option for option in executor.get('anyOf', []) if option.get('type') == 'string'), executor)
            selector['enum'] = ['host_agent', 'model_api'] if self.available('model_api') else ['host_agent']
        return definition

    def require(self, name):
        if not self.available(name):
            raise DependencyUnavailable(f"Component {name} is unavailable: {self.status.get(name, {}).get('reason', 'Not enabled in the loaded release')}")

