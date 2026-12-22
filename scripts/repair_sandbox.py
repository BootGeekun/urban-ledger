"""Run only fresh copies of parser tests in a networkless, read-only Linux namespace."""

from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from repair_proposal import PARSER, ROOT


HARNESS = """
import resource, sys, unittest
resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
sys.path.insert(0, '/deps')
suite = unittest.defaultTestLoader.discover('/suite/tests', pattern='test_*.py')
results = unittest.TestResult()
suite.run(results)
failed = [test.__class__.__module__ for test, _ in results.failures]
ok = (results.testsRun >= 2 and not results.errors and not results.skipped
      and not results.unexpectedSuccesses and not results.expectedFailures
      and failed == sys.argv[1:])
raise SystemExit(0 if ok else 1)
"""


def sandbox(folder, *expected_failure):
    import lxml
    import importlib.util
    # Do not mount the checkout, git metadata, the runner's home or the host's /tmp.
    # A missing namespace facility is a failure. There is no unsandboxed fallback.
    runtime = Path(sys.base_prefix).resolve()
    interpreter = Path(sys.executable).resolve().relative_to(runtime)
    cmd = [
        "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session",
        "--cap-drop", "ALL", "--clearenv", "--ro-bind", "/usr/lib", "/usr/lib",
        "--ro-bind", "/lib64", "/lib64", "--symlink", "usr/lib", "/lib",
        "--ro-bind", str(runtime / interpreter), f"/runtime/{interpreter}",
        "--ro-bind", str(runtime / "lib"), "/runtime/lib",
        "--setenv", "LD_LIBRARY_PATH", "/runtime/lib",
        "--ro-bind", str(Path(lxml.__file__).parent), "/deps/lxml",
        "--ro-bind", str(folder), "/suite", "--chdir", "/suite",
        f"/runtime/{interpreter}", "-ISB", "-c", HARNESS, *expected_failure,
    ]
    if (reader := importlib.util.find_spec("xlrd")) and reader.origin:
        cmd[1:1] = ["--ro-bind", str(Path(reader.origin).parent), "/deps/xlrd"]
    result = subprocess.run(cmd, env={}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=25)
    if result.returncode:
        raise ValueError("Isolated tests or sandbox setup failed")


def verify(changes):
    test, = (path for path in changes if path.startswith("tests/"))
    parser, = (path for path in changes if path.startswith("scripts/"))
    with TemporaryDirectory() as name:
        folder = Path(name)
        (folder / "scripts").mkdir()
        (folder / "tests").mkdir()
        if test.startswith("tests/test_collector_issue_"):
            # Registered collectors import observatory via source_registry.
            # Copy Python dependencies only. Repair targets remain separately allowlisted.
            for relative in ("scripts", "scripts/observatory"):
                source = ROOT / relative
                if source.is_symlink() or not source.is_dir():
                    raise ValueError("Invalid parser dependency directory")
                (folder / relative).mkdir(exist_ok=True)
                for script in source.glob("*.py"):
                    if script.is_symlink() or not script.is_file():
                        raise ValueError("Invalid parser dependency")
                    shutil.copyfile(script, folder / relative / script.name)
        else:
            shutil.copyfile(ROOT / PARSER, folder / PARSER)
            for existing in (ROOT / "tests").glob("test_*aichi*.py"):
                shutil.copyfile(existing, folder / "tests" / existing.name)
        (folder / test).write_text(changes[test], encoding="utf-8")
        sandbox(folder, Path(test).stem)
        print("修正前は追加した回帰テストだけが失敗しました。")
        (folder / parser).write_text(changes[parser], encoding="utf-8")
        sandbox(folder)
        print("修正後は隔離テストがすべて成功しました。")
