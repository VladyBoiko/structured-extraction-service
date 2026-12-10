"""Run the service: python -m src.api [--host 0.0.0.0] [--port 8000]

One worker only: the embedded Qdrant index (block 2) can be opened by one process, and conversations are kept in the
process. The first start downloads the embedding and reranker models and builds the index (several minutes).
"""

import argparse

import uvicorn

from .tracing import setup_logging


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.api", description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    setup_logging()        # JSON lines with the trace_id (src/api/tracing.py); uvicorn's own config is not used
    uvicorn.run("src.api.app:create_app", factory=True, host=args.host, port=args.port, workers=1,
                log_level="info", log_config=None, access_log=False)   # the middleware writes the access line
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
