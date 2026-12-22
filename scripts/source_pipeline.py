"""Check, prepare, and verify a registered public statistics source locally."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from collection_domains import PENDING_STATS
from source_registry import SCRIPTS, SOURCES
from source_update_errors import RETRY_HINT_ENV, fail


REVISION = re.compile(r"[a-zA-Z0-9._:+-]{1,160}")
ADAPTER_ENV = {
    RETRY_HINT_ENV, "HOME", "LANG", "PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "TZ", "USERPROFILE", "XDG_CONFIG_HOME",
    "SSL_CERT_DIR", "SSL_CERT_FILE", "ALL_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "all_proxy", "http_proxy", "https_proxy", "no_proxy",
}


def run_adapter(script, arguments, *, capture=False, appraisal_key=False):
    path = SCRIPTS / script
    if not path.is_file():
        raise ValueError(f"Source adapter is missing: {script}")
    # The data adapters need system, network and Git settings, but no Actions credentials.
    env = {key: value for key, value in os.environ.items() if key in ADAPTER_ENV or key.startswith("LC_")}
    # The check only reads the adopted L01 edition. Only the read-only preparation
    # job for XCT001 may need the subscription key, never a verifier or publisher.
    if appraisal_key and os.environ.get("REINFOLIB_API_KEY"):
        env["REINFOLIB_API_KEY"] = os.environ["REINFOLIB_API_KEY"]
    return subprocess.run(
        [sys.executable, "-B", str(path), *arguments], cwd=SCRIPTS.parent,
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else None,
    )


def validate_revision(revision):
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError("Expected a source revision of 1–160 letters, digits, or ._:+-")


def read_plan(contents):
    plan = json.loads(contents)
    if not isinstance(plan, dict) or type(plan.get("changed")) is not bool:
        raise ValueError("Expected a source plan with a boolean changed field")
    validate_revision(plan.get("revision"))
    return plan


def run_check(source, observation_dir=None):
    arguments = list(source.check_args)
    if source.pass_source:
        arguments.extend(("--source", source.id))
    if observation_dir is not None and source.observation is not None:
        arguments.extend(("--observation", str(observation_dir.absolute() / source.observation)))
    return run_adapter(source.check_script, arguments, capture=True)


def write_plan(contents, output):
    if output is None:
        sys.stdout.buffer.write(contents)
    else:
        output.write_bytes(contents)


def run_pipeline(args, source):
    if source.id in PENDING_STATS and args.mode in ("check", "prepare"):
        raise ValueError("Publisher awaits approval for Actions collection")
    if args.mode == "requirements":
        if source.requirements:
            print(source.requirements)
        return 0

    if args.mode == "check":
        result = run_check(source, args.observation_dir)
        if result.returncode == 0:
            read_plan(result.stdout)
        # Housing starts can emit a report on exit 65 for manual review.
        write_plan(result.stdout, args.output)
        return result.returncode

    patch = ("--patch", str(args.patch.absolute()))
    if source.pass_source:
        patch += ("--source", source.id)
    if args.mode == "offline":
        if not source.offline:
            raise ValueError(f"Offline verification is unavailable for {source.id}")
        return run_adapter(source.prepare_script, ("--offline", *patch)).returncode

    validate_revision(args.expected_revision)
    arguments = [f"--expected-revision={args.expected_revision}", *patch]
    if args.plan is not None:
        plan = read_plan(args.plan.read_bytes())
        if plan["revision"] != args.expected_revision:
            raise ValueError("The plan revision differs from the source-check output")
    if source.uses_plan:
        if args.plan is None:
            raise ValueError(f"Preparing {source.id} requires --plan")
        arguments.extend(("--plan", str(args.plan.absolute())))
    return run_adapter(source.prepare_script, arguments, appraisal_key=source.id == "appraisal-roads").returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    check = commands.add_parser("check", help="Check the public source and return its JSON plan")
    check.add_argument("--output", type=Path, help="Write the plan here instead of stdout")
    check.add_argument("--observation-dir", type=Path, help="Optional directory for source-specific check inputs")
    prepare = commands.add_parser("prepare", help="Prepare a patch for the checked revision")
    prepare.add_argument("--plan", type=Path, help="JSON emitted by check")
    prepare.add_argument("--expected-revision", required=True)
    offline = commands.add_parser("offline", help="Verify retained data for a source with an offline adapter")
    requirements = commands.add_parser("requirements", help="Print the source's preparation requirements file, if any")
    for command in (check, prepare, offline, requirements):
        command.add_argument("--source", choices=SOURCES, required=True)
    for command in (prepare, offline):
        command.add_argument("--patch", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        status = run_pipeline(args, SOURCES[args.source])
    except (OSError, ValueError) as error:
        fail(parser, error)
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    raise SystemExit(main())
