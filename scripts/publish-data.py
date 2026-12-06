"""Ordinary-account cooperative maintenance and explicit legacy recovery."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pharos.data_publication import Publication, snapshot


def _knowledge_arguments(commands):
    parser = commands.add_parser('knowledge', help='Inspect and stage unused knowledge-store files')
    actions = parser.add_subparsers(dest='operation', required=True)
    inventory = actions.add_parser('inventory')
    inventory.add_argument('--compare', action='append', default=[], metavar='RECEIPT')
    for operation in ('preview', 'stage'):
        action = actions.add_parser(operation)
        action.add_argument('receipt')
        action.add_argument('--reference-root', type=Path, action='append', default=[])
        if operation == 'stage':
            action.add_argument('--expect', required=True)
            action.add_argument('--destination', type=Path, required=True)
    verify = actions.add_parser('verify')
    verify.add_argument('sha256')
    compact = actions.add_parser('compact', help='Compress the exact original in its NTFS location')
    compact.add_argument('receipt')
    compact.add_argument('--expect', required=True, metavar='RECEIPT_SHA256')


def _knowledge(args):
    from pharos import knowledge_maintenance as maintenance
    if args.operation == 'inventory':
        return maintenance.inventory(args.root, args.compare)
    if args.operation == 'preview':
        return maintenance.preview(args.root, args.receipt, args.reference_root)
    if args.operation == 'stage':
        return maintenance.stage(args.root, args.receipt, args.reference_root, args.expect, args.destination)
    if args.operation == 'compact':
        return maintenance.compact(args.root, args.receipt, args.expect)
    return maintenance.verify_stage(args.root, args.sha256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('inventory', help='Read the complete generation and original migration fingerprint')
    commands.add_parser('status', help='Read the active maintenance journal')
    _knowledge_arguments(commands)
    start = commands.add_parser('begin', help='Enter persistent maintenance for two reviewed generations')
    start.add_argument('--staging', type=Path, required=True)
    start.add_argument('--source-sha', required=True)
    start.add_argument('--candidate-sha', required=True)
    start.add_argument('--previous-pid', type=int, help='First adoption only: previous unguarded service PID')
    start.add_argument('--previous-port', type=int, help='First adoption only: previous unguarded service port')
    edit = commands.add_parser('begin-edit', help='Maintain the current root without moving it, using a reviewed backup')
    edit.add_argument('--backup', type=Path, required=True)
    edit.add_argument('--source-sha', required=True)
    edit.add_argument('--previous-pid', type=int)
    edit.add_argument('--previous-port', type=int)
    for name in ('position','activate','recover','rollback','finish-rollback','retain','serve-private','adopt-cooperative','legacy-acl-status'):
        sub = commands.add_parser(name)
        sub.add_argument('--transaction', required=True)
        if name == 'activate':
            sub.add_argument('--final-sha', required=True)
        if name == 'adopt-cooperative':
            sub.add_argument('--source-sha', required=True)
            sub.add_argument('--current-sha', required=True)
        if name == 'retain' or name == 'rollback':
            sub.add_argument('--reviewed-sha', required=name == 'retain', help='Bind the complete reviewed generation')
        if name == 'serve-private':
            sub.add_argument('--config', type=Path, required=True)
            sub.add_argument('--port', type=int, required=True)
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('This data publisher requires Windows NTFS')
    job = Publication(args.root)
    if args.action == 'knowledge':
        result = _knowledge(args)
    elif args.action == 'inventory':
        result = snapshot(args.root)
    elif args.action == 'status':
        result = job.read() if job.access.paused() else {'maintenance': False}
    elif args.action == 'begin':
        if (args.previous_pid is None) != (args.previous_port is None):
            parser.error('Supply both previous PID and port, or neither for a cooperating installation')
        result = job.begin(args.staging, args.source_sha, args.candidate_sha,
            previous=None if args.previous_pid is None else {'pid':args.previous_pid, 'port':args.previous_port})
    elif args.action == 'begin-edit':
        if (args.previous_pid is None) != (args.previous_port is None):
            parser.error('Supply both previous PID and port, or neither for a cooperating installation')
        result = job.begin_edit(args.backup, args.source_sha,
            previous=None if args.previous_pid is None else {'pid':args.previous_pid, 'port':args.previous_port})
    elif args.action == 'adopt-cooperative':
        result = job.adopt_cooperative(args.transaction, args.source_sha, args.current_sha)
    elif args.action == 'legacy-acl-status':
        result = job.legacy_acl_status(args.transaction)
    elif args.action == 'activate':
        result = job.activate(args.transaction, args.final_sha)
    elif args.action == 'retain':
        result = job.retain(args.transaction, args.reviewed_sha)
    elif args.action == 'rollback':
        result = job.rollback(args.transaction, reviewed_sha=args.reviewed_sha)
    elif args.action == 'serve-private':
        import uvicorn
        from pharos.api import _validate_token, create_app
        from pharos.config import load
        from pharos.service import ResearchService
        token = _validate_token(os.environ.get('PHAROS_MAINTENANCE_HTTP_TOKEN'))
        if not token or token == os.environ.get('PHAROS_HTTP_TOKEN') or not 1 <= args.port <= 65535:
            parser.error('Private acceptance needs a distinct secret token and a valid private port')
        config = load(args.config)
        if Path(config['data_root']).resolve() != job.root or Path(config['lean_project']).resolve() != job.root / 'lean':
            parser.error('The reviewed configuration must use the final data and Lean paths')
        with job.work(args.transaction) as owner:
            service = ResearchService(job.root, config=config)
            service.access = owner
            uvicorn.run(create_app(service, token=token), host='127.0.0.1', port=args.port,
                        proxy_headers=False, access_log=False)
        result = {'status':'private_session_ended', 'public_access':'maintenance'}
    else:
        result = getattr(job, args.action.replace('-', '_'))(args.transaction)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
