import json
import sys

MARKER = "===RESULT==="

job = json.load(sys.stdin)
scope = {"inputs": job["inputs"]}
exec(job["code"], scope)  # noqa: S102 - runs only inside the sandbox container
print(MARKER)
print(json.dumps(scope.get("result")))
