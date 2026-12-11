"""Run the gateway: python -m ccg.gateway --config gateway.yaml"""
import argparse
from pathlib import Path

import uvicorn
import yaml

from .app import create_app

ap = argparse.ArgumentParser()
ap.add_argument("--config", default="gateway.yaml")
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8080)
args = ap.parse_args()
uvicorn.run(create_app(yaml.safe_load(Path(args.config).read_text())), host=args.host, port=args.port)
