"""Run the actual ClawMetry dashboard/receiver against isolated local storage.

No installed daemon, configuration, or runtime transcripts are modified.
Run from the repository checkout after installing its dependencies.
"""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description='Run an isolated ClawMetry reference collector.')
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18900)
    args = parser.parse_args()
    state = args.state_dir.expanduser().resolve()
    empty = state / 'empty-runtime'
    (empty / 'workspace').mkdir(parents=True, exist_ok=True)
    (empty / 'agents/main/sessions').mkdir(parents=True, exist_ok=True)
    os.environ.update({
        'CLAWMETRY_LOCAL_STORE_PATH': str(state / 'clawmetry.duckdb'),
        'CLAWMETRY_NO_CLOUD': '1', 'CLAWMETRY_NO_TELEMETRY': '1',
        'OPENCLAW_DATA_DIR': str(empty), 'OPENCLAW_HOME': str(empty / 'workspace'),
        'CLAWMETRY_OPENCLAW_DIR': str(empty),
    })
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import dashboard
    from waitress import serve
    dashboard.detect_config()
    print(f'Isolated ClawMetry: http://127.0.0.1:{args.port}', flush=True)
    serve(dashboard.app, host='127.0.0.1', port=args.port, threads=6)


if __name__ == '__main__':
    main()
