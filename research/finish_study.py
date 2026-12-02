"""Complete the local study release after the experiment process exits."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import errno
import json
from pathlib import Path
import select
import subprocess
import sys

from audit_coverage import ROOT, audit

PROJECT = ROOT.parents[1]
DOCUMENTS = (
    'QubitFlow Experimental Results.docx',
    'QubitFlow Research Findings and Interpretation.docx',
)


def write_state(status, **details):
    path = ROOT / 'report_pipeline.json'
    data = {'status': status, 'utc': datetime.now(timezone.utc).isoformat(), **details}
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)
    print(json.dumps(data), flush=True)


def wait_for_process(pid):
    """Use an OS process-exit event and avoid polling or relaunching workers."""
    with closing(select.kqueue()) as queue:
        event = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD,
                              fflags=select.KQ_NOTE_EXIT)
        try:
            notifications = queue.control([event], 1)
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                return
            raise
        if not notifications or not notifications[0].fflags & select.KQ_NOTE_EXIT:
            raise RuntimeError(f'Unexpected process notification: {notifications}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--after-pid', type=int, help='Existing experiment process')
    parser.add_argument('--document-python', type=Path, required=True)
    parser.add_argument('--renderer', type=Path, required=True)
    args = parser.parse_args()
    for path in (args.document_python, args.renderer):
        if not path.is_file():
            parser.error(f'Missing document dependency: {path}')

    if args.after_pid:
        write_state('waiting_for_experiments', study_pid=args.after_pid)
        wait_for_process(args.after_pid)

    coverage = audit()
    if not coverage['complete']:
        write_state('experiments_incomplete', coverage=coverage['phases'], errors=coverage['errors'])
        return 2

    jobs = [
        ('computing_analysis_tables', [sys.executable, 'research/analyze_study.py', '--final']),
        ('replaying_archived_schedules', [sys.executable, 'research/verify_release.py']),
        ('plotting_verified_results', [sys.executable, 'research/plot_study.py']),
        ('building_raw_results', [str(args.document_python), 'research/build_raw_report.py']),
        ('building_interpretation', [str(args.document_python), 'research/build_insights_report.py']),
    ]
    for stage, cmd in jobs:
        write_state(stage, source_hash=coverage['frozen_source'])
        subprocess.run(cmd, cwd=PROJECT, check=True)

    render_dir = ROOT / 'analysis' / 'document_qa'
    documents = []
    for filename in DOCUMENTS:
        document = ROOT / 'reports' / filename
        output = render_dir / document.stem
        write_state('rendering_reports', document=filename)
        subprocess.run([str(args.document_python), str(args.renderer), str(document),
                        '--output_dir', str(output)], cwd=PROJECT, check=True)
        pages = sorted(output.glob('page-*.png'))
        if not pages:
            raise RuntimeError(f'Render did not produce any pages for {filename}')
        documents.append({'path': str(document.relative_to(ROOT)), 'pages': len(pages),
                          'render_directory': str(output.relative_to(ROOT))})
    write_state('rendered_pending_visual_review', documents=documents,
                source_hash=coverage['frozen_source'])
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        write_state('report_pipeline_failed', error=f'{type(error).__name__}: {error}')
        raise
