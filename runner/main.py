import base64
import os
import subprocess
import time
import uuid
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

app = FastAPI(title="CodeJudge Sandbox Runner")

SANDBOX_IMAGE = os.getenv("SANDBOX_IMAGE", "codejudge-sandbox:latest")
DEFAULT_MAX_OUTPUT_BYTES = int(os.getenv("MAX_OUTPUT_BYTES", "65536"))


class RunRequest(BaseModel):
    language: Literal["python", "c", "cpp", "java"]
    source_code: str
    stdin_data: str = ""
    time_limit_ms: int = Field(default=2000, ge=100, le=15000)
    memory_limit_mb: int = Field(default=128, ge=32, le=512)
    max_output_bytes: int = Field(default=DEFAULT_MAX_OUTPUT_BYTES, ge=1024, le=1048576)


class RunResponse(BaseModel):
    verdict: Literal[
        "OK",
        "Compilation Error",
        "Runtime Error",
        "Time Limit Exceeded",
        "Memory Limit Exceeded",
        "Output Limit Exceeded",
        "Internal Error",
    ]
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    duration_ms: int = 0


def _build_inner_command(language: str) -> str:
    decode = 'python3 -c "import os,base64; open(\'/sandbox/{fn}\',\'wb\').write(base64.b64decode(os.environ[\'CODE_B64\']))"'
    if language == "python":
        return (
            decode.format(fn="main.py")
            + " && exec python3 /sandbox/main.py"
        )
    if language == "c":
        return (
            decode.format(fn="main.c")
            + " && (gcc -O2 /sandbox/main.c -o /sandbox/main 2>/sandbox/compile.err || { cat /sandbox/compile.err >&2; exit 99; })"
            + " && exec /sandbox/main"
        )
    if language == "cpp":
        return (
            decode.format(fn="main.cpp")
            + " && (g++ -O2 -std=c++17 /sandbox/main.cpp -o /sandbox/main 2>/sandbox/compile.err || { cat /sandbox/compile.err >&2; exit 99; })"
            + " && exec /sandbox/main"
        )
    if language == "java":
        return (
            decode.format(fn="Main.java")
            + " && (javac -d /sandbox /sandbox/Main.java 2>/sandbox/compile.err || { cat /sandbox/compile.err >&2; exit 99; })"
            + " && exec java -Xmx96m -cp /sandbox Main"
        )
    raise ValueError(f"Unsupported language: {language}")


@app.get("/health")
def health():
    try:
        res = subprocess.run(
            ["docker", "image", "inspect", SANDBOX_IMAGE],
            capture_output=True,
            text=True,
            timeout=5,
        )
        image_ready = res.returncode == 0
    except Exception:
        image_ready = False
    return {"status": "ok" if image_ready else "degraded", "sandbox_image": SANDBOX_IMAGE, "image_ready": image_ready}


@app.post("/run", response_model=RunResponse)
def run_code(req: RunRequest):
    cid = f"cj-run-{uuid.uuid4().hex[:12]}"
    code_b64 = base64.b64encode(req.source_code.encode("utf-8")).decode("ascii")
    inner_cmd = _build_inner_command(req.language)

    # Allow extra compile headroom for compiled languages while still enforcing tight wall limit
    compile_overhead_s = 6.0 if req.language in ("c", "cpp", "java") else 1.5
    timeout_s = (req.time_limit_ms / 1000.0) + compile_overhead_s

    docker_cmd = [
        "docker", "run",
        "--rm",
        "-i",
        "--name", cid,
        "--network=none",
        "--read-only",
        "--tmpfs", "/sandbox:rw,exec,nosuid,size=64m,uid=65534,gid=65534,mode=0700",
        "--user", "65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=32",
        f"--memory={req.memory_limit_mb}m",
        f"--memory-swap={req.memory_limit_mb}m",
        "--cpus=1.0",
        "-e", f"CODE_B64={code_b64}",
        SANDBOX_IMAGE,
        "sh", "-c", inner_cmd,
    ]

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            docker_cmd,
            input=req.stdin_data.encode("utf-8"),
            capture_output=True,
            timeout=timeout_s,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        stdout_bytes = proc.stdout or b""
        stderr_bytes = proc.stderr or b""

        if len(stdout_bytes) > req.max_output_bytes or len(stderr_bytes) > req.max_output_bytes:
            return RunResponse(
                verdict="Output Limit Exceeded",
                stdout=stdout_bytes[:1024].decode("utf-8", errors="replace"),
                stderr="Output exceeded maximum allowed bytes.",
                exit_code=proc.returncode,
                duration_ms=duration_ms,
            )

        stdout_text = stdout_bytes.decode("utf-8", errors="replace")
        stderr_text = stderr_bytes.decode("utf-8", errors="replace")

        if proc.returncode == 0:
            return RunResponse(
                verdict="OK",
                stdout=stdout_text,
                stderr=stderr_text,
                exit_code=0,
                duration_ms=duration_ms,
            )

        if proc.returncode == 99:
            return RunResponse(
                verdict="Compilation Error",
                stdout="",
                stderr=stderr_text[:4096],
                exit_code=99,
                duration_ms=duration_ms,
            )

        if proc.returncode == 137:
            return RunResponse(
                verdict="Memory Limit Exceeded",
                stdout=stdout_text[:1024],
                stderr=stderr_text[:2048] or "Process killed (memory limit exceeded).",
                exit_code=137,
                duration_ms=duration_ms,
            )

        return RunResponse(
            verdict="Runtime Error",
            stdout=stdout_text[:2048],
            stderr=stderr_text[:4096],
            exit_code=proc.returncode,
            duration_ms=duration_ms,
        )

    except subprocess.TimeoutExpired:
        duration_ms = int((time.monotonic() - t0) * 1000)
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=5)
        return RunResponse(
            verdict="Time Limit Exceeded",
            stdout="",
            stderr=f"Execution exceeded time limit ({req.time_limit_ms} ms).",
            exit_code=124,
            duration_ms=duration_ms,
        )
    except Exception as exc:
        duration_ms = int((time.monotonic() - t0) * 1000)
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=5)
        return RunResponse(
            verdict="Internal Error",
            stdout="",
            stderr=f"Runner internal error: {exc}",
            exit_code=-1,
            duration_ms=duration_ms,
        )
