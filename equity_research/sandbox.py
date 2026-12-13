import json
import subprocess
import uuid

from equity_research import config

IMAGE = "equity-sandbox"
TIMEOUT_SECONDS = 20
MARKER = "===RESULT==="
OUTPUT_CHARS = 2000
MEMORY = "256m"
KILLED_EXIT_CODE = 137


def build_image() -> None:
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, str(config.ROOT_DIR / "sandbox")],
                   check=True, capture_output=True)


def docker_command(name: str) -> list[str]:
    return ["docker", "run", "--rm", "-i", "--name", name,
            "--network", "none",
            "--memory", MEMORY, "--memory-swap", MEMORY, "--cpus", "1", "--pids-limit", "64",
            "--read-only", "--tmpfs", "/tmp:size=16m",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            IMAGE]


def run_python(code: str, inputs: dict) -> dict:
    name = f"sandbox-{uuid.uuid4().hex[:12]}"
    job = json.dumps({"code": code, "inputs": inputs})
    try:
        finished = subprocess.run(docker_command(name), check=False, input=job, capture_output=True,
                                  text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # stopping the docker client does not stop the container, so kill it by name
        subprocess.run(["docker", "kill", name], check=False, capture_output=True)
        return {"ok": False, "stdout": "", "result": None, "error": f"timed out after {TIMEOUT_SECONDS} s"}
    except FileNotFoundError:
        return {"ok": False, "stdout": "", "result": None, "error": "docker is not installed"}

    stdout, _, result_text = finished.stdout.rpartition(MARKER)
    if finished.returncode != 0 or not result_text.strip():
        error = finished.stderr.strip().splitlines()
        last_line = f"exit code {finished.returncode}"
        if error:
            last_line = error[-1]
        if finished.returncode == KILLED_EXIT_CODE:
            last_line = f"killed, probably for using more than {MEMORY} of memory"
        return {"ok": False, "stdout": finished.stdout[:OUTPUT_CHARS], "result": None, "error": last_line}
    return {"ok": True, "stdout": stdout[:OUTPUT_CHARS], "result": json.loads(result_text), "error": ""}


if __name__ == "__main__":
    build_image()
    print(run_python("result = sum(inputs.values())", {"a": 1, "b": 2}))
