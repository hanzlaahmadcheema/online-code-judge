import httpx
import pytest

from app.config import settings
from app.models import Problem, TestCase, User
from app.seed import seed_demo, seed_essentials
from app.worker import run_against_runner


def _runner_reachable() -> bool:
    try:
        r = httpx.get(f"{settings.RUNNER_URL}/health", timeout=2.0)
        return r.status_code == 200 and r.json().get("image_ready") is True
    except Exception:
        return False


def test_seed_idempotency(db_session):
    admin = seed_essentials(db_session)
    seed_demo(db_session, admin)
    count_u1 = db_session.query(User).count()
    count_p1 = db_session.query(Problem).count()
    count_tc1 = db_session.query(TestCase).count()

    # Run seed a second time -> zero duplicates
    admin2 = seed_essentials(db_session)
    seed_demo(db_session, admin2)
    assert db_session.query(User).count() == count_u1
    assert db_session.query(Problem).count() == count_p1
    assert db_session.query(TestCase).count() == count_tc1
    assert count_p1 >= 10
    assert count_tc1 >= 100


@pytest.mark.skipif(not _runner_reachable(), reason="Docker sandbox runner not running")
def test_execution_engine_verdicts_python_and_cpp():
    # Accepted (Python & C++)
    assert run_against_runner("python", "print(sum(map(int, input().split())))", "2 3\n", 2000, 128)["verdict"] == "OK"
    assert run_against_runner("cpp", "#include <iostream>\nusing namespace std;\nint main(){int a,b;cin>>a>>b;cout<<a+b;return 0;}", "2 3\n", 2000, 128)["verdict"] == "OK"

    # Compilation Error (C++)
    ce = run_against_runner("cpp", "int main() { syntax_error_here }", "", 2000, 128)
    assert ce["verdict"] == "Compilation Error"

    # Runtime Error (Python & C++)
    assert run_against_runner("python", "raise RuntimeError('boom')", "", 2000, 128)["verdict"] == "Runtime Error"
    assert run_against_runner("cpp", "int main(){return 1;}", "", 2000, 128)["verdict"] == "Runtime Error"

    # Time Limit Exceeded (Infinite loop)
    assert run_against_runner("python", "while True:\n    pass", "", 1000, 128)["verdict"] == "Time Limit Exceeded"
    assert run_against_runner("cpp", "int main(){while(1){} return 0;}", "", 1000, 128)["verdict"] == "Time Limit Exceeded"

    # Memory Limit Exceeded (Memory bomb)
    mle_py = run_against_runner("python", "a = bytearray(200 * 1024 * 1024)", "", 2000, 64)
    assert mle_py["verdict"] in ("Memory Limit Exceeded", "Runtime Error")

    # Output Limit Exceeded (Huge output)
    ole = run_against_runner("python", "print('A' * 200000)", "", 2000, 128)
    assert ole["verdict"] == "Output Limit Exceeded"


@pytest.mark.skipif(not _runner_reachable(), reason="Docker sandbox runner not running")
def test_malicious_submissions_contained():
    # 1. Fork bomb (blocked by --pids-limit=32)
    fork_bomb = "import os\nfor _ in range(100):\n    try:\n        os.fork()\n    except Exception:\n        break\n"
    fb = run_against_runner("python", fork_bomb, "", 2000, 128)
    assert fb["verdict"] in ("OK", "Runtime Error", "Time Limit Exceeded")

    # 2. Network access attempt (blocked by --network=none)
    net_try = "import urllib.request\nurllib.request.urlopen('http://1.1.1.1', timeout=1)\n"
    net = run_against_runner("python", net_try, "", 2000, 128)
    assert net["verdict"] == "Runtime Error"

    # 3. Host file read attempt (non-root + isolated container)
    host_try = "print(open('/etc/shadow').read())\n"
    hf = run_against_runner("python", host_try, "", 2000, 128)
    assert hf["verdict"] == "Runtime Error"
