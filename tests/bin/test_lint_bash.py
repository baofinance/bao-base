"""bin/lint-bash's command-substitution check must not report arithmetic expansion.

The check finds command substitutions by looking for `$(`, which also matches the `$((` that opens an
arithmetic expansion. Arithmetic contains no command and so has no exit status to check: reporting it
asks the author to put a `disable=command-substitution` comment on correct code, and every comment
added for a false positive makes the real findings harder to pick out.
"""

import os
import subprocess
from pathlib import Path

BAO_BASE = Path(__file__).resolve().parents[2]
RUN = BAO_BASE / "run"

FINDING = "Command substitution used as argument without error checking"


def run_lint(cwd, target):
    done = subprocess.run(
        [str(RUN), "lint-bash", "--lint", str(target)],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    return done.returncode, done.stdout + done.stderr


def lint(tmp_path, body):
    """Run bin/lint-bash over a directory holding one script, and return its combined output."""
    (tmp_path / "subject.sh").write_text("#!/usr/bin/env bash\n" + body)
    return run_lint(BAO_BASE, tmp_path)[1]


def test_arithmetic_expansion_is_not_reported(tmp_path):
    assert FINDING not in lint(tmp_path, 'index=1\necho "step $((index + 1))"\n')


def test_command_substitution_is_still_reported(tmp_path):
    # the control: without it, a check that reports nothing at all would pass the test above
    assert FINDING in lint(tmp_path, 'echo "today $(date)"\n')


# A script without an extension, as most entry points in bin/ are, is found by its shebang. Only the first
# line is a shebang: the same text on a later line is not, and does not make the file a bash script.


def test_a_script_without_extension_is_found_by_its_shebang(tmp_path):
    (tmp_path / "subject").write_text('#!/usr/bin/env bash\necho "today $(date)"\n')
    assert FINDING in run_lint(BAO_BASE, tmp_path)[1]


def test_a_shebang_after_the_first_line_does_not_make_a_bash_script(tmp_path):
    # the control: a discovery that took every file holding a shebang line would pass the test above.
    # The folder then holds no bash file, which is not an error: a run that failed would also print no finding.
    (tmp_path / "subject").write_text('not a script\n#!/usr/bin/env bash\necho "today $(date)"\n')
    status, output = run_lint(BAO_BASE, tmp_path)
    assert status == 0, output
    assert FINDING not in output


def ignore_project(tmp_path, ignore_lines):
    """A directory holding one failing script, plus the .lint-bash-ignore read from the WORKING dir."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "subject.sh").write_text('#!/usr/bin/env bash\necho "today $(date)"\n')
    (tmp_path / ".lint-bash-ignore").write_text(ignore_lines)
    return tmp_path


def test_an_ignored_file_is_not_checked(tmp_path):
    project = ignore_project(tmp_path, "bin/subject.sh\n")
    status, output = run_lint(project, project / "bin")
    assert status == 0, output
    assert FINDING not in output


def test_a_file_absent_from_the_ignore_list_is_still_checked(tmp_path):
    # the control: an ignore file that excluded everything would pass the test above for the wrong reason
    project = ignore_project(tmp_path, "# nothing ignored\n")
    status, output = run_lint(project, project / "bin")
    assert status != 0
    assert FINDING in output


def test_a_stale_ignore_entry_is_reported(tmp_path):
    # the list must not outlive what it excuses, so a path that no longer exists fails the run
    project = ignore_project(tmp_path, "bin/subject.sh\nbin/deleted-long-ago.sh\n")
    status, output = run_lint(project, project / "bin")
    assert status != 0
    assert "bin/deleted-long-ago.sh" in output


# `--check` and `--write` run shfmt, downloading it with curl into $HOME/.local/bin when it is not there.
# The release host can answer with an HTTP error status and an XML body. The run must then stop with
# curl's error, and must not leave an executable at the install path: the next run would take it for
# shfmt and try to run the XML.

CURL_STUB = """#!/usr/bin/env bash
# Stands in for curl, answering an HTTP error status as curl 8.5.0 does: with --fail, the error on stderr,
# exit 22 and no output file; without it, the body saved as the output file and exit 0.
# CURL_STUB_HTTP_ERROR gives the status to answer with; unset, the file CURL_STUB_SERVES is served.
set -euo pipefail
output=""
fail=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) output="$2"; shift 2 ;;
    -f | --fail) fail=true; shift ;;
    *) shift ;;
  esac
done
if [[ -n "${CURL_STUB_HTTP_ERROR:-}" ]]; then
  if [[ "${fail}" == true ]]; then
    echo "curl: (22) The requested URL returned error: ${CURL_STUB_HTTP_ERROR}" >&2
    exit 22
  fi
  printf '\\n<?xml version="1.0" encoding="utf-8"?><Error><Code>ServerBusy</Code></Error>' >"${output}"
  exit 0
fi
cp "${CURL_STUB_SERVES}" "${output}"
"""

SHFMT_STUB = """#!/usr/bin/env bash
# Stands in for a downloaded shfmt: reports a version of its own, and finds nothing to format.
if [[ "${1:-}" == "--version" ]]; then
  echo "v0.0.0-stub"
fi
"""


def format_check_with_stub_curl(tmp_path, env):
    """Run `lint-bash --check` with a fresh HOME, so shfmt is downloaded, through the stub curl.

    Returns the exit status, the combined output, and the path shfmt is installed at."""
    home = tmp_path / "home"
    home.mkdir()
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "curl").write_text(CURL_STUB)
    (stubs / "curl").chmod(0o755)
    (tmp_path / "subject.sh").write_text("#!/usr/bin/env bash\necho hello\n")
    done = subprocess.run(
        [str(RUN), "lint-bash", "--check", str(tmp_path / "subject.sh")],
        cwd=BAO_BASE,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            **env,
            # shfmt's version is logged at the default verbosity; a quiet run of the suite exports a lower one
            "BAO_BASE_VERBOSITY": "0",
            "HOME": str(home),
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        },
    )
    return done.returncode, done.stdout + done.stderr, home / ".local" / "bin" / "shfmt"


def test_a_failed_download_is_reported_and_leaves_no_executable(tmp_path):
    status, output, shfmt = format_check_with_stub_curl(tmp_path, {"CURL_STUB_HTTP_ERROR": "503"})
    assert status != 0
    assert "curl: (22)" in output, output
    assert "syntax error" not in output, output
    assert not os.access(shfmt, os.X_OK), f"{shfmt} was left executable"


def test_a_downloaded_shfmt_is_installed_and_used(tmp_path):
    # the control: the install path works through the stub curl, so the test above does not pass because
    # the path is broken in some other way
    served = tmp_path / "served-shfmt"
    served.write_text(SHFMT_STUB)
    status, output, shfmt = format_check_with_stub_curl(tmp_path, {"CURL_STUB_SERVES": str(served)})
    assert status == 0, output
    assert "v0.0.0-stub" in output, output
    assert os.access(shfmt, os.X_OK)
