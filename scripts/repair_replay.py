"""Read-only collection replay in disposable copies of trusted main.

No PR checkout, model output, issue text, Actions credentials or publishing
commands are passed to a collector. Only the deterministic renderer is used.
"""

import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from collection_domains import PENDING_STATS, pending
from land_archive import read
from land_sources import L01, L02, SERIES as LAND_SERIES
from project_sources import COLLECTOR_DOMAINS
from repair_advice import Fault, advice_modules
from repair_plan import Plan, modules, result, scalar, target, transform, TRANSFORMS
from repair_proposal import ROOT
from source_pipeline import read_plan
from source_registry import EXCEL_OBSERVATION, SOURCES


def probe(source, error, *, advice=False):
    """Inspect arguments only along the terminal exception chain, never log lines."""
    allowed = modules(source)
    # Match the exact, trusted path, never a basename or exception text.
    diagnostics = advice_modules(source) if advice else allowed
    locations = {ROOT / "scripts" / (name + ".py"): name for name in diagnostics}
    seen = set()
    possible = {}
    fault = None
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, OSError) or type(error).__name__ in {"RetrySource", "PublicationPending", "LocalUpdateError"}:
            return None
        tb = error.__traceback__
        while tb:
            frame, line, tb = tb.tb_frame, tb.tb_lineno, tb.tb_next
            file = Path(frame.f_code.co_filename)
            name = frame.f_code.co_name
            module = locations.get(file.resolve())
            if not module:
                continue
            if advice and isinstance(error, (ValueError, TypeError, LookupError, NameError, AttributeError,
                                             ArithmeticError, RuntimeError, AssertionError)):
                candidate = Fault(module, line, type(error).__name__)
                try:
                    func, _ = candidate.original()
                except ValueError:
                    pass
                else:
                    if func.name != "main":
                        fault = candidate
            if module not in allowed:
                continue  # Nested parsers are never eligible for executable proposals.
            try:
                _, _, fn = target(file.stem, name)
                parser = frame.f_globals[name]
                if parser.__code__ is not frame.f_code:
                    continue
                args = {n.arg: frame.f_locals[n.arg] for n in fn.args.args + fn.args.kwonlyargs}
            except (AttributeError, KeyError, ValueError):
                continue
            for key, value in args.items():
                if not scalar(value):
                    continue
                for rule in TRANSFORMS:
                    if transform(rule, value) == value:
                        continue
                    try:
                        plan = Plan(file.stem, name, key, args, rule, [])
                        Plan.read(source, plan.encode())
                        try:
                            parser(**args)
                        except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError):
                            pass
                        else:
                            continue
                        expected = result(parser(**plan.canonical()))
                        plan = Plan(file.stem, name, key, args, rule, expected)
                        possible[plan.encode()] = plan
                    except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError):
                        continue
        error = error.__cause__ or error.__context__
    return next(iter(possible.values())) if len(possible) == 1 else fault


def run_script(source, output, script, args, packet):
    # This process has only a clean environment. A passing run must actually
    # exercise the failed call with the same arguments and established result.
    hit = False
    plan = Plan.read(source, packet) if packet else None

    def profile(frame, event, value):
        nonlocal hit
        if (frame.f_code.co_name != plan.function or
                frame.f_code.co_filename != str(ROOT / "scripts" / (plan.module + ".py"))):
            return
        if event == "call" and all(frame.f_locals.get(k) == v for k, v in plan.inputs.items()):
            active.add(id(frame))
        elif event == "return" and id(frame) in active:
            active.remove(id(frame))
            if result(value) == plan.expected:
                hit = True

    active = set()
    sys.argv = [str(ROOT / "scripts" / script), *args]
    if plan:
        sys.setprofile(profile)
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    except (Exception, SystemExit) as error:
        sys.setprofile(None)
        if not isinstance(error, SystemExit) or error.code not in (0, None):
            if not plan and not (isinstance(error, SystemExit) and error.code in (75, 77)):
                candidate = probe(source, error, advice=True)
                if candidate:
                    output.write_text(candidate.encode())
            return 1
    finally:
        sys.setprofile(None)
    if hit:
        output.write_text(packet)
    return 0


def replay_env(folder):
    # Keep temporary Git indexes and regenerated data inside this replay.
    return {"PATH": os.environ["PATH"], "HOME": str(folder), "TMPDIR": str(folder), "LANG": "C.UTF-8"}


def restore(folder, script, *args):
    subprocess.run([sys.executable, "-B", f"scripts/{script}.py", *args, "--install"],
                   cwd=folder / "repo", env=replay_env(folder), stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240, check=True)


def restore_for_rebuild(folder, source, paths):
    """Resolve adopted inputs before checkout replaces manifests and some of their raw files."""
    from table_restore import sources_for
    from verify_public_data import CHECKS, include_reading_guard, select_checks

    checks = include_reading_guard(select_checks(paths)[0])
    if sources_for(checks):
        restore(folder, "table_restore", "--checks", *checks)
    if checks == CHECKS:
        restore(folder, "land_restore", "--all")
    elif L02.name in checks and source != L02.name:
        # A registry change also verifies the current L02 release. A direct
        # L02 collection already restored the entire series for preparation.
        year = read(ROOT, L02 / "manifest.json")["year"]
        restore(folder, "land_restore", "--series", "L02", "--year", str(year))


def verify_fresh(source, folder):
    """Repeat the real rebuild on freshly collected data inside the disposable repo."""
    from source_update_pr import git, patch_tree, review_commit, sha
    from project_history_index import index_bytes, index_path, PUBLISHED
    if ROOT.resolve() != (folder / "repo").resolve() or Path.cwd() != ROOT.resolve():
        raise ValueError("Expected a disposable replay checkout")
    base = sha(git("rev-parse", "HEAD"))
    if source in COLLECTOR_DOMAINS:
        from project_history_review import ORIGINALS, collected_originals, validate_inspection
        directory = ROOT / PUBLISHED / source
        additions = []
        for path in sorted((folder / "history" / source).glob("*.json")):
            if (directory / path.name).exists():
                continue
            data = path.read_bytes()
            validate_inspection(source, data, path.name)
            additions.append((path.name, data))
            (directory / path.name).write_bytes(data)
        if not additions:
            raise ValueError("No observation to verify")
        index = ROOT / index_path(source)
        index.write_bytes(index_bytes(source, additions, index.read_bytes()))
        for path, blob in collected_originals(source, folder, f"{ORIGINALS}/{source}", {}).items():
            target = ROOT / path
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(git("cat-file", "blob", blob))
        git("add", "--", "data")
        tree = sha(git("write-tree"))
    else:
        tree, paths = patch_tree(source, base, folder / "proposal.patch")
        restore_for_rebuild(folder, source, paths)
        if source in LAND_SERIES:
            # The patch contains no raw bytes. Recheck the official candidate
            # inside the isolated clone. This path has no upload capability.
            from land_updates import candidates, verify
            verified = folder / "rechecked"
            verify(ROOT, source, base, folder / "proposal.patch", verified)
            for row in candidates(ROOT, source, tree, git)[0]:
                target = ROOT / row["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                (verified / (row["sha256"] + ".zip")).replace(target)
    commit = review_commit(base, tree, "Disposable data replay")
    git("checkout", "--quiet", "--detach", "--force", commit)
    subprocess.run([sys.executable, "-B", "scripts/verify_public_data.py", "--base", base],
                   env=replay_env(folder), check=True)


def collect(case, folder, packet=""):
    source = case.source
    observation = folder / "call"
    repo = folder / "repo"

    def run(script, *args):
        cmd = [sys.executable, "-B", "scripts/repair_replay.py", source, str(observation), packet,
               script, *map(str, args)]
        return subprocess.run(cmd, env=replay_env(folder),
                              cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=240)

    if source in COLLECTOR_DOMAINS:
        from project_history_review import source_settings, DISCOVERY_COLLECTOR
        collector, _, _ = source_settings(source)
        history = folder / "history"
        shutil.copytree(repo / "data/published/project-history" / source, history / source)
        args = ["--source", source, "--history-dir", history]
        if collector == DISCOVERY_COLLECTOR:
            args += ["--originals-dir", folder / "originals", "--record-coverage"]
        execution = run(Path(collector).name, *args)
        if (execution.returncode == 0 and collector == DISCOVERY_COLLECTOR
                and len(list((history / source).glob("*.json"))) >
                len(list((repo / "data/published/project-history" / source).glob("*.json")))
                and not (history / ".complete").exists()):
            return None
    else:
        entry = SOURCES[source]
        extra = ["--source", source] if entry.pass_source else []
        args = [*entry.check_args, *extra]
        # Excel can write a fresh observation. Municipal offers use this option
        # to *read* an unmerged proposal, which is never an input to replay.
        if entry.observation == EXCEL_OBSERVATION:
            args += ["--observation", folder / entry.observation]
        execution = run(entry.check_script, *args)
        if execution.returncode == 0:
            plan = read_plan(execution.stdout)
            if case.stage in ("prepare", "rebuild"):
                if not plan["changed"]:
                    return None
                path = folder / "plan.json"
                path.write_bytes(execution.stdout)
                restore(folder, "table_restore", "--prepare", source, "--plan", str(path))
                if source in LAND_SERIES or source == "appraisal-roads":
                    restore(folder, "land_restore", "--prepare", source, "--plan", str(path))
                elif source == "station-passengers" and case.stage == "rebuild":
                    rows = read(repo, L01 / "manifest.json")["archives"]
                    restore(folder, "land_restore", "--series", "L01", "--year", str(max(row["year"] for row in rows)))
                args = [*extra, "--patch", folder / "proposal.patch", "--expected-revision", plan["revision"]]
                if entry.uses_plan:
                    args += ["--plan", path]
                execution = run(entry.prepare_script, *args)
                if execution.returncode == 0 and not (folder / "proposal.patch").is_file():
                    return None
        elif case.stage == "prepare":
            return None
    if not observation.exists() or bool(packet) != (execution.returncode == 0):
        return None
    if packet and case.stage == "rebuild":
        subprocess.run([sys.executable, "-B", "scripts/repair_replay.py", "verify-fresh", source, str(folder)],
                       env=replay_env(folder),
                       cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=360)
    observed = observation.read_text()
    if packet and observed != packet:
        return None
    if observed.startswith("fault:") and not packet:
        return Fault.read(source, observed)
    return Plan.read(source, observed)


def replay(case, *, plan=None, issue=None):
    """Only a main-derived deterministic patch may run online. Never execute bytes from a PR."""
    # A previously opened incident is not permission to resume a paused publisher.
    if case.source in PENDING_STATS or case.source in pending(COLLECTOR_DOMAINS):
        return None
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        repo = folder / "repo"
        env = {**replay_env(folder), "GIT_TERMINAL_PROMPT": "0"}

        def git(*args):
            subprocess.run(["git", *args], cwd=folder, env=env, check=True, timeout=100,
                           stdin=subprocess.DEVNULL, capture_output=True)

        git("clone", "--quiet", "--no-checkout", "--shared", str(ROOT), str(repo))
        git("-C", str(repo), "checkout", "--quiet", "--detach", os.environ["GITHUB_SHA"])
        if plan:
            path, code = next(iter(plan.files(issue).items()))
            (repo / path).write_text(code, encoding="utf-8")
            git("-C", str(repo), "add", "--", path)
            git("-C", str(repo), "-c", "user.name=Replay", "-c", "user.email=replay@example.invalid",
                "commit", "--quiet", "-m", "Disposable parser check")
        return collect(case, folder, plan.encode() if plan else "")


if __name__ == "__main__":
    if sys.argv[1] == "verify-fresh":
        verify_fresh(sys.argv[2], Path(sys.argv[3]))
        raise SystemExit(0)
    _, source, path, packet, script, *args = sys.argv
    raise SystemExit(run_script(source, Path(path), script, args, packet))
