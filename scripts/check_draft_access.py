"""Verify the editorial workload identity, without writing files or using inference."""
import sys

from issue_analysis_transport import TransportError, check_draft_access


if __name__ == "__main__":
    try:
        check_draft_access()
    except TransportError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
