"""Ordinary-account cooperative maintenance and explicit legacy recovery."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pharos.data_publication import Publication, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('inventory', help='Read the complete generation and original migration fingerprint')
    commands.add_parser('status', help='Read the active maintenance journal')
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
    if args.action == 'inventory':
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
