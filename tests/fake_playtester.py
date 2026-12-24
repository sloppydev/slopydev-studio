"""Stands in for Google's agent: speaks ACP on stdin/stdout and behaves as FAKE_MODE says."""

import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Bridge"))
import slopydev_playtest_store as store


def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def main():
    mode, prompts, run = os.environ["FAKE_MODE"], 0, None
    for line in sys.stdin:
        message = json.loads(line)
        method, params = message.get("method"), message.get("params", {})
        if method == "session/new":
            args = params["mcpServers"][0]["args"]
            run = store.Run(pathlib.Path(args[args.index("--run") + 1]))
            send({"id": message["id"], "result": {"sessionId": "s1"}})
        elif method == "session/prompt":
            prompts += 1
            if prompts == 1:
                (run.folder / "prompt.txt").write_text(params["prompt"][0]["text"], encoding="utf-8")
                call = {"kind": "edit", "title": "Edit Hero.cpp"}
                options = [{"optionId": "yes", "kind": "allow_once"}, {"optionId": "no", "kind": "reject_once"}]
                send({"id": 900, "method": "session/request_permission", "params": {"toolCall": call, "options": options}})
                (run.folder / "answer.json").write_text(sys.stdin.readline(), encoding="utf-8")
            if mode == "forgets" and prompts == 2 or mode == "good":
                run.finish({"verdict": "pass"})
            if mode == "hangs":
                run.finish({"verdict": "pass"})
                continue  # Google's program sometimes never says that it is done
            if mode == "dies":
                sys.exit(1)
            send({"id": message["id"], "result": {"stopReason": "end_turn"}})
        elif "id" in message:
            send({"id": message["id"], "result": {}})


if __name__ == "__main__":
    main()
