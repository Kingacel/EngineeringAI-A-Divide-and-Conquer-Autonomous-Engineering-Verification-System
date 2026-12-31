"""Command line: `python -m engineering_agent analyse model.json` | `agent "task" [files...]` | `tools`.

HOW IT WORKS: a thin wrapper around Session/EngineeringAgent. `analyse` is the non-AI pipeline,
`agent` runs the LLM loop (or the offline router if no endpoint), `demo` writes a sample model.
"""
import argparse
import json
import sys
from pathlib import Path

from .agent.agent import EngineeringAgent
from .agent.tools import Session
from .building import building_model


def main(argv=None):
    ap = argparse.ArgumentParser(prog="engineering_agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyse"); a.add_argument("model"); a.add_argument("--unit"); a.add_argument("--out", default="agent_output")
    g = sub.add_parser("agent"); g.add_argument("task"); g.add_argument("files", nargs="*"); g.add_argument("--out", default="agent_output")
    d = sub.add_parser("demo"); d.add_argument("path", nargs="?", default="demo_model.json")
    v = sub.add_parser("viewer"); v.add_argument("model"); v.add_argument("--unit"); v.add_argument("--out", default="viewer.html")
    ap_ = sub.add_parser("api"); ap_.add_argument("--port", type=int, default=8000)
    sub.add_parser("tools")
    args = ap.parse_args(argv)
    if args.cmd == "demo":
        from .core.model import model_to_dict
        Path(args.path).write_text(json.dumps(model_to_dict(building_model()), indent=1)); print("wrote", args.path); return 0
    if args.cmd == "api":
        from .api import server
        sys.argv = ["api", "--port", str(args.port)]; server.main(); return 0
    if args.cmd == "viewer":
        from .viewer import export_viewer
        ag = EngineeringAgent(Session(out_dir=Path(".")))
        r = json.loads(ag.call_tool("import_model", {"path": args.model, "unit": args.unit}))
        if r.get("state") != "READY_FOR_ANALYSIS":
            print(json.dumps(r)); return 2
        ag.call_tool("analyse_model", {}); print(export_viewer(ag.sess.result, args.out)); return 0
    ag = EngineeringAgent(Session(out_dir=Path(getattr(args, "out", "agent_output"))))
    if args.cmd == "tools":
        for t in ag.tools.values():
            print(f"{t.name}: {t.description}")
        return 0
    if args.cmd == "analyse":
        r = json.loads(ag.call_tool("import_model", {"path": args.model, "unit": args.unit}))
        print(json.dumps(r, indent=1))
        if r.get("state") != "READY_FOR_ANALYSIS":
            return 2
        print(json.dumps(json.loads(ag.call_tool("analyse_model", {})), indent=1))
        print(json.dumps(json.loads(ag.call_tool("write_report", {})), indent=1)); return 0
    out = ag.run(args.task, args.files); print(out["answer"]); return 0


if __name__ == "__main__":
    sys.exit(main())
