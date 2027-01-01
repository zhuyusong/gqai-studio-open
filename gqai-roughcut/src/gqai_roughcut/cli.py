from __future__ import annotations

import argparse
import json
from pathlib import Path

from .builder import build


def main() -> None:
    parser = argparse.ArgumentParser(prog="gqai-roughcut")
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("build", help="prepare the base video and manifest")
    command.add_argument("video", type=Path)
    command.add_argument("output_directory", type=Path)
    command.add_argument("--voiceover", type=Path)
    command.add_argument("--duration-owner", choices=("voice", "video", "shortest"),
                         default="voice")
    command.add_argument("--fps", type=int, default=30)
    command.add_argument("--alignment", type=Path)
    serve = sub.add_parser("serve", help="open the local rough-cut studio")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        uvicorn.run("gqai_roughcut.webapp:app", host=args.host, port=args.port,
                    reload=args.reload)
        return
    value = build(args.video, args.output_directory, voiceover=args.voiceover,
                  duration_owner=args.duration_owner, fps=args.fps,
                  alignment=args.alignment)
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
