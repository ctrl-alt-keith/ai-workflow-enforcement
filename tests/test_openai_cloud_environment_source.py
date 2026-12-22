"""Validate the nonsecret cloud setup inputs without running the installer."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "cloud-environments" / "openai"


def aws_install_block():
    installer = (ROOT / "install.sh").read_text()
    return installer.split("# Verify the official AWS CLI v2 archive", 1)[1].split(
        "\n", 1)[1].split('if ! test -x "$TOOLS/bin/kubectl"', 1)[0]


def op_setup_for_fixture(tools, probe_passes=True, probe_source=None):
    installer = (ROOT / "install.sh").read_text()
    marker = "python3 - <<'OP_WRAPPER_SETUP'\n"
    setup = installer.split(marker, 1)[1].split("\nOP_WRAPPER_SETUP", 1)[0]
    source_root = "Path('/workspace/.onboarding-tools')"
    if setup.count(source_root) != 1:
        raise ValueError("Cannot isolate op setup from the live tools directory")
    source = "Path('/workspace/ai-workflow-enforcement/enforcement/op_runtime.py')"
    if setup.count(source) != 1:
        raise ValueError("Cannot resolve the canonical op runtime source")
    runtime = ROOT.parents[1] / "enforcement/op_runtime.py"
    probe = "Path('/workspace/secrets-lifecycle/scripts/check_cloud_op_compat.py')"
    if setup.count(probe) != 1:
        raise ValueError("Cannot isolate the compatibility probe")
    stub = tools / "startup-probe.py"
    stub.write_text(
        "import os, sys\n"
        "assert 'OP_SERVICE_ACCOUNT_TOKEN' not in os.environ\n"
        f"assert sys.argv[1] == {str(probe_source or runtime)!r}\n"
        f"sys.exit({0 if probe_passes else 1})\n")
    return setup.replace(source_root, f"Path({str(tools)!r})", 1).replace(
        source, f"Path({str(runtime)!r})", 1).replace(probe, f"Path({str(stub)!r})", 1)


class OpenAICloudEnvironmentSourceTests(unittest.TestCase):
    def test_installer_parses_without_running(self):
        subprocess.run(["bash", "-n", str(ROOT / "install.sh")], check=True)

    def test_managed_python_setup_requires_versioned_entrypoint_and_seeded_pip(self):
        installer = (ROOT / "install.sh").read_text()
        setup = installer.split("# Stage CPython", 1)[1].split("\n", 1)[1]
        setup = setup.split("# Linode CLI: hash-locked", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            tools = Path(directory)
            bin_dir = tools / "bin"
            bin_dir.mkdir()
            managed = tools / "python/cpython/bin/python3.13"
            managed.parent.mkdir(parents=True)
            venv_command = tools / "venv-command"
            venv_command.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                '  "-I -c "*) test -z "${FIXTURE_WRONG_VERSION:-}" || exit 7 ;;\n'
                '  "-I -m pip --version") test -z "${FIXTURE_BROKEN_PIP_MODULE:-}" || exit 8 ;;\n'
                '  "--version") exit 0 ;;\n'
                '  *) exit 6 ;;\n'
                'esac\n'
            )
            venv_command.chmod(0o755)
            managed.write_text(
                "#!/bin/sh\n"
                'test "$*" = "-I -m venv $4" || exit 4\n'
                'test "$PIP_CONFIG_FILE" = /dev/null && test "$PIP_NO_INDEX" = 1 || exit 5\n'
                'mkdir -p "$4/bin"\n'
                'cp "$TOOLS/venv-command" "$4/bin/python"\n'
                'if [ -z "${FIXTURE_MISSING_PIP:-}" ]; then\n'
                '  cp "$4/bin/python" "$4/bin/pip"\n'
                'fi\n'
            )
            managed.chmod(0o755)
            uv = bin_dir / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import os, re, sys\nfrom pathlib import Path\n"
                "bin_dir = Path(os.environ['UV_PYTHON_BIN_DIR'])\n"
                "tools = bin_dir.parent\n"
                "assert sys.argv[1:-1] == ['--system-certs', '--no-config', '--no-cache',"
                " 'python', 'install', '--install-dir', str(tools / 'python')]\n"
                "assert re.fullmatch(r'cpython@3\\.13\\.[0-9]+', sys.argv[-1])\n"
                "link = bin_dir / 'python3.13'\n"
                "if not link.is_symlink():\n"
                "    link.symlink_to(tools / 'python/cpython/bin/python3.13')\n"
                "if os.environ.get('FIXTURE_DEFAULT_ALIAS'):\n"
                "    (bin_dir / 'python3').symlink_to(link)\n"
            )
            uv.chmod(0o755)
            env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "TOOLS": str(tools)}
            script = ('set -euo pipefail\n' + setup
                      + 'test "$(command -v python3.13)" = "$TOOLS/bin/python3.13"\n')

            def run_setup(**overrides):
                return subprocess.run(
                    ["bash", "--noprofile", "--norc", "-c", script],
                    env={**env, **overrides}, capture_output=True, text=True,
                )

            for _ in range(2):
                result = run_setup()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((bin_dir / "python").exists())
                self.assertFalse((bin_dir / "python3").exists())
            self.assertEqual(run_setup(FIXTURE_WRONG_VERSION="1").returncode, 7)
            self.assertEqual(run_setup(FIXTURE_BROKEN_PIP_MODULE="1").returncode, 8)
            default_alias = run_setup(FIXTURE_DEFAULT_ALIAS="1")
            self.assertNotEqual(default_alias.returncode, 0)
            self.assertIn("would override the platform default python3", default_alias.stderr)
            (bin_dir / "python3").unlink()
            missing_pip = run_setup(FIXTURE_MISSING_PIP="1")
            self.assertNotEqual(missing_pip.returncode, 0)
            self.assertIn("/bin/pip", missing_pip.stderr)
            self.assertFalse(list(tools.glob(".python-probe.*")))
            alias = bin_dir / "python3.13"
            alias.unlink()
            alias.symlink_to(sys.executable)
            conflict = run_setup()
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("did not install the managed python3.13 entrypoint", conflict.stderr)
            self.assertEqual(alias.readlink(), Path(sys.executable))

    def test_linode_cli_setup_recovers_from_failed_sync_and_refuses_collisions(self):
        installer = (ROOT / "install.sh").read_text()
        block = "# Linode CLI: hash-locked" + installer.split(
            "# Linode CLI: hash-locked", 1)[1].split("# Shared npm CLI inventory", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = root / "tools"
            (tools / "bin").mkdir(parents=True)
            fake_bin = root / "fake-bin"
            fake_bin.mkdir()
            calls = root / "calls"
            managed = fake_bin / "managed-python"
            managed.write_text(
                f"#!{sys.executable}\n"
                "import os, pathlib, sys\n"
                "with open(os.environ['FAKE_CALLS'], 'a') as log: log.write('python ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                "venv = pathlib.Path(sys.argv[-1])\n"
                "(venv / 'bin').mkdir(parents=True, exist_ok=True)\n"
                "(venv / 'pyvenv.cfg').write_text('home = fixture\\n')\n"
                "cli = venv / 'bin/linode-cli'\n"
                "cli.write_text('#!/bin/sh\\ncase \"$*\" in\\n  \"--skip-config --version\") exit 0 ;;\\n  \"--skip-config --help\") exit 0 ;;\\n  *) exit 8 ;;\\nesac\\n')\n"
                "cli.chmod(0o755)\n"
            )
            uv = fake_bin / "uv"
            uv.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                "with open(os.environ['FAKE_CALLS'], 'a') as log: log.write('uv ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                "sys.exit(23 if os.environ.get('FAKE_SYNC_FAIL') else 0)\n"
            )
            managed.chmod(0o755)
            uv.chmod(0o755)
            env = {"PATH": f"{fake_bin}:/usr/bin:/bin", "TOOLS": str(tools),
                   "managed_python": str(managed), "linode_requirements": str(root / "lock.txt"),
                   "FAKE_CALLS": str(calls)}
            (root / "lock.txt").write_text("fixture\n")

            def run(**overrides):
                return subprocess.run(["bash", "--noprofile", "--norc", "-c",
                                       "set -euo pipefail\n" + block],
                                      env={**env, **overrides}, capture_output=True, text=True)

            link = tools / "bin/linode-cli"
            link.symlink_to("/bin/false")
            self.assertIn("unrelated linode-cli entrypoint", run().stderr)
            self.assertFalse(calls.exists(), "collision must stop before venv mutation")
            link.unlink()
            venv = tools / "linode-cli"
            venv.mkdir()
            self.assertIn("unrelated linode-cli environment", run().stderr)
            self.assertFalse(calls.exists(), "unrelated venv must not be replaced")
            venv.rmdir()

            self.assertEqual(run(FAKE_SYNC_FAIL="1").returncode, 23)
            self.assertFalse(link.exists(), "failed sync must not expose an entrypoint")
            for _ in range(2):
                result = run()
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(link.readlink(), Path("../linode-cli/bin/linode-cli"))
            lines = calls.read_text().splitlines()
            python_calls = [line for line in lines if line.startswith("python ")]
            self.assertEqual(len(python_calls), 3)
            self.assertIn("-m venv --upgrade", python_calls[-1])
            uv_calls = [line for line in lines if line.startswith("uv ")]
            self.assertEqual(len(uv_calls), 3)
            self.assertTrue(all("--require-hashes" in line and "--no-build" in line
                                and "--default-index https://pypi.org/simple" in line
                                for line in uv_calls))

    def test_executor_path_write_or_verified_read_only_reuse(self):
        installer = (ROOT / "install.sh").read_text()
        setup = installer.split("<<'TASK_PATH_SETUP'\n", 1)[1].split("\nTASK_PATH_SETUP", 1)[0]
        capture_path = next(line for line in installer.splitlines() if line.startswith("executor_path="))
        setup_call = next(line for line in installer.splitlines() if line.endswith("<<'TASK_PATH_SETUP'"))
        setup_call = setup_call.replace("python3", shlex.quote(sys.executable), 1)
        write_record = installer.rsplit("\nTASK_PATH_SETUP\n", 1)[1]
        cases = (
            ("writable", None, False, True, ""),
            ("read-only-matching", "managed", True, True, ""),
            ("independent-matching", "independent", True, True, ""),
            ("read-only-missing", None, True, False, "cannot write executor config"),
            ("read-only-unverified-executor", "managed", True, False, "cannot write executor config"),
            ("independent-conflict", "independent", False, False, "independently configured executor PATH"),
            ("shadowed-op", "managed", True, False, "does not resolve managed op"),
            ("shadowed-python", "managed", True, False, "does not resolve managed python3.13"),
            ("alternate-config-home", "managed", True, False, "active executor configuration location"),
        )
        for case, policy, read_only, succeeds, error in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                home, tools = root / "agent", root / "tools"
                local_bin = home / ".local/bin"
                local_bin.mkdir(parents=True)
                config = home / ".codex/config.toml"
                config.parent.mkdir()
                managed = ":".join((str(local_bin), str(tools / "bin"), str(tools / "go/bin"),
                                    str(tools / "node_modules/.bin"), "/usr/bin", "/bin"))
                content = 'approval_policy = "never"\n'
                if policy:
                    setting = "shell_environment_policy.set.PATH = " + json.dumps(managed) + "\n"
                    if policy == "managed":
                        setting = "# BEGIN managed cloud tool PATH\n" + setting + "# END managed cloud tool PATH\n"
                    content = setting + content
                config.write_text(content)
                for name in ("op-runtime.py", "bin/gh", "bin/aws", "bin/kubectl", "bin/terraform", "bin/python3.13", "bin/linode-cli",
                             "go/bin/go", "node_modules/.bin/claude", "node_modules/.bin/markdownlint-cli2"):
                    target = tools / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("#!/bin/sh\nexit 0\n")
                    target.chmod(0o755)
                (tools / "bin/op").symlink_to("../op-runtime.py")
                if case == "shadowed-op":
                    (local_bin / "op").symlink_to(tools / "bin/gh")
                if case == "shadowed-python":
                    (local_bin / "python3.13").symlink_to(tools / "bin/gh")
                inherited = managed if policy and case not in (
                    "read-only-unverified-executor", "independent-conflict",
                ) else "/usr/bin:/bin"
                env = {"HOME": str(home), "PATH": inherited}
                if case == "alternate-config-home":
                    env["CODEX_HOME"] = str(root / "other")
                body = setup.replace("/home/agent", str(home)).replace("/workspace/.onboarding-tools", str(tools))
                if read_only:
                    body = ("import errno\nfrom pathlib import Path\n"
                            "def read_only(*args, **kwargs):\n"
                            "    raise OSError(errno.EROFS, 'fixture read-only filesystem')\n"
                            "Path.write_text = read_only\n") + body
                record = tools / "cloud-build.json"
                script = (f"set -euo pipefail\nTOOLS={shlex.quote(str(tools))}\n"
                          f"build_record={shlex.quote(str(record))}\nbuild_sources=fixture\n"
                          f"{capture_path}\nexport PATH={shlex.quote(managed)}\n"
                          f"{setup_call}\n{body}\nTASK_PATH_SETUP\n"
                          + write_record)
                result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, succeeds, result.stderr)
                self.assertEqual(record.exists(), succeeds)
                if case == "writable":
                    parsed = tomllib.loads(config.read_text())
                    self.assertEqual(parsed["approval_policy"], "never")
                    self.assertEqual(parsed["shell_environment_policy"]["set"]["PATH"], managed)
                else:
                    self.assertEqual(config.read_text(), content)
                if error:
                    self.assertIn(error, result.stderr)
                elif read_only:
                    self.assertIn("verified the existing executor PATH policy", result.stdout)

    def test_branch_installer_binds_executed_bytes_and_discards_stale_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = root / ".onboarding-tools"
            tools.mkdir()
            package = root / "ai-workflow-enforcement/enforcement"
            package.mkdir(parents=True)
            (package / "cloud_setup_source.py").write_text(
                "import json, os, sys\nfrom pathlib import Path\n"
                "data = {'build_mode': 'branch' if '--build-branch' in sys.argv else 'main'}\n"
                "if os.environ.get('FIXTURE_DRIFT'):\n"
                "    counter = Path(os.environ['FIXTURE_DRIFT'])\n"
                "    data['drift'] = counter.exists()\n"
                "    counter.touch()\n"
                "print(json.dumps(data))\n"
            )
            source = (ROOT / "install.sh").read_text()
            prefix = source.split("export PIP_CACHE_DIR", 1)[0].replace("/workspace", str(root))
            recheck = source.split('rm -r "$op_download_dir"\n', 1)[1].split("# Install the same CLI router", 1)[0]
            write_record = source.rsplit("\nTASK_PATH_SETUP\n", 1)[1]
            installer = root / "installer.sh"
            candidate = prefix + (
                'test ! -e "$build_record"\n'
                'if [[ -n "$branch_inputs" ]]; then\n'
                '  test "$(cat "$branch_inputs/op_runtime.py")" = fixture-router\n'
                '  test "$(cat "$branch_inputs/cloud_task_start.py")" = fixture-launcher\n'
                '  test "$(cat "$linode_requirements")" = fixture-requirements\n'
                'fi\n'
                'if [[ ${FIXTURE_FAIL:-} ]]; then exit 27; fi\n'
            ) + recheck + write_record
            installer.write_text(candidate)
            binaries = root / "bin"
            binaries.mkdir()
            git = binaries / "git"
            git.write_text('#!/bin/sh\nfor arg do last=$arg; done\ncase $last in\n'
                           '*:cloud-environments/openai/install.sh) cat "$FIXTURE_INSTALLER" ;;\n'
                           '*:cloud-environments/openai/linode-cli-requirements.txt) printf %s fixture-requirements ;;\n'
                           '*:enforcement/op_runtime.py) printf %s fixture-router ;;\n'
                           '*:enforcement/cloud_task_start.py) printf %s fixture-launcher ;;\n'
                           '*) exit 10 ;;\nesac\n')
            git.chmod(0o755)
            env = {"PATH": f"{binaries}:/usr/bin:/bin", "TMPDIR": str(root),
                   "FIXTURE_INSTALLER": str(installer)}
            options = ["--build-branch", "fixture/router", "--reviewed-branch-tip", "a" * 40]

            def execute(path, arguments, **kwargs):
                return subprocess.run(["bash", *path, *arguments], capture_output=True, text=True,
                                      env=kwargs.pop("env", env), **kwargs)

            record = tools / "cloud-build.json"
            self.assertEqual(execute([str(installer)], []).returncode, 0)
            self.assertEqual(json.loads(record.read_text())["build_mode"], "main")
            stopped = execute([str(installer)], options, env={**env, "FIXTURE_FAIL": "1"})
            self.assertEqual(stopped.returncode, 27, stopped.stderr)
            self.assertFalse(record.exists())
            drift = execute([str(installer)], options, env={**env, "FIXTURE_DRIFT": str(root / "counter")})
            self.assertNotEqual(drift.returncode, 0)
            self.assertIn("build sources changed", drift.stderr)
            self.assertFalse(record.exists())
            self.assertEqual(execute([str(installer)], options).returncode, 0)
            self.assertEqual(json.loads(record.read_text())["build_mode"], "branch")
            self.assertFalse(list(root.glob("tmp.*")), "temporary branch inputs survived")

            wrong = root / "wrong.sh"
            wrong.write_text(candidate + "\n")
            for execution in (execute([str(wrong)], options), execute(["-s", "--"], options, input=candidate)):
                self.assertNotEqual(execution.returncode, 0)
                self.assertIn("differs from the reviewed hosted branch", execution.stderr)
            self.assertIn("Use no arguments", execute([str(installer)], options[:-1]).stderr)
            record.unlink()
            record.symlink_to(installer)
            self.assertIn("unrelated Cloud build record", execute([str(installer)], []).stderr)
            self.assertEqual(installer.read_text(), candidate)

    def test_published_domains_are_in_saved_network_policy(self):
        policy = json.loads((ROOT / "configuration.json").read_text())["http_network_policy"]
        self.assertTrue({"api.ui.com", "awscli.amazonaws.com", "*.linodelke.net",
                         "*.linodeobjects.com", "*.grafana.com", "cak.grafana.net",
                         "openai.com"}.issubset(set(policy["allowed_hosts"])))

    def test_aws_cli_install_requires_pinned_signer_and_archive_signature(self):
        installer = (ROOT / "install.sh").read_text()
        self.assertIn("FB5DB77FD5C118B80511ADA8A6310ACC4672475C", installer)
        self.assertIn('gpg --homedir "$TOOLS/aws-gnupg" --batch --verify', installer)
        self.assertIn('"$TOOLS/downloads/aws-cli-installer/aws/install"', installer)
        self.assertNotIn("--skip-signature-verification", installer)

    def test_aws_cli_install_stops_before_extract_on_bad_key_or_signature(self):
        block = aws_install_block()
        fingerprint = "FB5DB77FD5C118B80511ADA8A6310ACC4672475C"
        for case, presented in (("wrong-key", "0" * 40), ("bad-signature", fingerprint)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                tools = root / "tools"
                (tools / "bin").mkdir(parents=True)
                (tools / "downloads").mkdir()
                stale = tools / "aws-cli/keep"
                stale.parent.mkdir()
                stale.write_text("prior install")
                fake = root / "fake-bin"
                fake.mkdir()
                (fake / "curl").write_text(
                    "#!/usr/bin/env python3\nimport pathlib,sys\n"
                    "out=pathlib.Path(sys.argv[sys.argv.index('-o')+1])\n"
                    "out.write_text(\"readonly AWS_CLI_PGP_KEY='-----BEGIN PGP PUBLIC KEY BLOCK-----\\n"
                    "fixture\\n-----END PGP PUBLIC KEY BLOCK-----'\\n\" if any('install.sh' in x for x in sys.argv[1:]) else 'fixture')\n")
                (fake / "gpg").write_text(
                    "#!/usr/bin/env python3\nimport os,pathlib,sys\n"
                    "args=sys.argv[1:]\n"
                    "if '--show-keys' in args:\n"
                    " print(':'.join(['fpr']+['']*8+[os.environ['FAKE_FPR'],'']))\n"
                    "elif '--import' in args: pathlib.Path(os.environ['FAKE_MARKER']).write_text('import')\n"
                    "elif '--verify' in args and os.environ['FAKE_CASE']=='bad-signature': sys.exit(1)\n")
                (fake / "unzip").write_text(
                    "#!/usr/bin/env python3\nimport os,pathlib\n"
                    "pathlib.Path(os.environ['FAKE_MARKER']).write_text('extract')\n")
                for name in ("curl", "gpg", "unzip"):
                    (fake / name).chmod(0o755)
                marker = root / "marker"
                env = dict(os.environ, TOOLS=str(tools), FAKE_FPR=presented,
                           FAKE_CASE=case, FAKE_MARKER=str(marker),
                           PATH=f"{fake}:{os.environ['PATH']}")
                result = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block],
                                        env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(stale.exists(), "failed verification must preserve prior install")
                if case == "wrong-key":
                    self.assertIn("Unexpected AWS CLI signing key", result.stderr)
                    self.assertFalse(marker.exists())
                else:
                    self.assertEqual(marker.read_text(), "import")
                    self.assertTrue((tools / "downloads/awscliv2.zip.sig").exists())

    def test_aws_cli_install_recovers_missing_bin_link_and_then_skips_downloads(self):
        block = aws_install_block()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / "tools"
            (tools / "bin").mkdir(parents=True)
            (tools / "downloads").mkdir()
            old_extract = tools / "downloads/aws-cli-installer/old"
            old_extract.parent.mkdir()
            old_extract.write_text("stale extraction")
            stale = tools / "aws-cli/v2/2.39.4"
            stale.mkdir(parents=True)
            (stale / "old").write_text("interrupted install")
            (tools / "aws-cli/v2/current").symlink_to("2.39.4")
            fake = root / "fake-bin"
            fake.mkdir()
            (fake / "curl").write_text(
                "#!/usr/bin/env python3\nimport os,pathlib,sys\n"
                "args=sys.argv[1:]\n"
                "with open(os.environ['FAKE_DOWNLOAD_LOG'],'a') as stream: stream.write('download\\n')\n"
                "out=pathlib.Path(args[args.index('-o')+1])\n"
                "out.write_text(\"readonly AWS_CLI_PGP_KEY='-----BEGIN PGP PUBLIC KEY BLOCK-----\\n"
                "fixture\\n-----END PGP PUBLIC KEY BLOCK-----'\\n\" if any('install.sh' in x for x in args) else 'fixture')\n")
            (fake / "gpg").write_text(
                "#!/usr/bin/env python3\nimport sys\n"
                "if '--show-keys' in sys.argv: print(':'.join(['fpr']+['']*8+"
                "['FB5DB77FD5C118B80511ADA8A6310ACC4672475C','']))\n")
            (fake / "unzip").write_text(
                "#!/usr/bin/env python3\nimport os,pathlib,shutil,sys\n"
                "args=sys.argv[1:]\n"
                "target=pathlib.Path(args[args.index('-d')+1])/'aws/install'\n"
                "target.parent.mkdir(parents=True,exist_ok=True)\n"
                "shutil.copy2(os.environ['FAKE_INSTALLER'],target)\n")
            installer = root / "fake-aws-install"
            installer.write_text(
                "#!/bin/sh\nset -eu\n"
                "while test $# -gt 0; do\n"
                "  case \"$1\" in\n"
                "    -i) install_dir=$2; shift 2 ;;\n"
                "    -b) bin_dir=$2; shift 2 ;;\n"
                "    *) exit 64 ;;\n"
                "  esac\n"
                "done\n"
                "test ! -e \"$install_dir/v2/current\" || exit 23\n"
                "mkdir -p \"$install_dir/v2/2.39.4/bin\" \"$bin_dir\"\n"
                "cp \"$FAKE_AWS_STUB\" \"$install_dir/v2/2.39.4/bin/aws\"\n"
                "ln -s 2.39.4 \"$install_dir/v2/current\"\n"
                "ln -s \"$install_dir/v2/current/bin/aws\" \"$bin_dir/aws\"\n")
            aws_stub = root / "aws-stub"
            aws_stub.write_text("#!/bin/sh\necho 'aws-cli/2.39.4 Python/3.13 Linux/x86_64'\n")
            for path in (fake / "curl", fake / "gpg", fake / "unzip", installer, aws_stub):
                path.chmod(0o755)
            downloads = root / "downloads.log"
            env = dict(os.environ, TOOLS=str(tools), FAKE_INSTALLER=str(installer),
                       FAKE_AWS_STUB=str(aws_stub), FAKE_DOWNLOAD_LOG=str(downloads),
                       PATH=f"{fake}:{os.environ['PATH']}")
            for _ in range(2):
                result = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block],
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((tools / "bin/aws").is_symlink())
                self.assertFalse((stale / "old").exists())
                self.assertFalse(old_extract.exists())
                self.assertEqual(len(downloads.read_text().splitlines()), 3)

    def test_op_entrypoint_clean_and_repeat_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            (tools / "bin").mkdir()
            setup = op_setup_for_fixture(tools)
            for _ in range(2):
                subprocess.run([sys.executable, "-c", setup], check=True)
                self.assertEqual(
                    (tools / "bin/op").readlink(), Path("../op-runtime.py")
                )
                expected = (ROOT.parents[1] / "enforcement/op_runtime.py").read_bytes()
                self.assertEqual((tools / "op-runtime.py").read_bytes(), expected)
                self.assertEqual((tools / "direct/bin/op").read_bytes(), expected)
                startup = ROOT.parents[1] / "enforcement/cloud_task_start.py"
                self.assertEqual((tools / "cloud-task-start.py").read_bytes(), startup.read_bytes())
                self.assertFalse((tools / "task-start.ready").exists())

    def test_op_entrypoint_refuses_unrelated_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            (tools / "bin").mkdir()
            (tools / "bin/op").write_text("unrelated")
            setup = op_setup_for_fixture(tools)
            result = subprocess.run(
                [sys.executable, "-c", setup], capture_output=True, text=True
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((tools / "bin/op").read_text(), "unrelated")

    def test_op_setup_uses_branch_inputs_then_returns_to_main_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            (tools / "bin").mkdir()
            branch = tools / "branch"
            branch.mkdir()
            runtime = branch / "op_runtime.py"
            launcher = branch / "cloud_task_start.py"
            runtime.write_bytes(b"branch router\n")
            launcher.write_bytes(b"branch startup\n")
            setup = op_setup_for_fixture(tools, probe_source=runtime)
            (tools / "op-runtime.py").mkdir()
            refused = subprocess.run([sys.executable, "-c", setup], env={"CAK_SETUP_BRANCH_INPUTS": str(branch)},
                                     capture_output=True, text=True)
            self.assertIn("unrelated op runtime", refused.stderr)
            self.assertFalse((tools / "cloud-task-start.py").exists())
            (tools / "op-runtime.py").rmdir()
            traced_setup = (
                "import shutil\nfrom pathlib import Path\n"
                "copy = shutil.copyfile\n"
                "def checked_copy(source, destination):\n"
                f"    if Path(destination).name != 'cloud-task-start.py':\n"
                f"        assert Path({str(tools / 'cloud-task-start.py')!r}).read_bytes() == b'branch startup\\n'\n"
                "    return copy(source, destination)\n"
                "shutil.copyfile = checked_copy\n"
            ) + setup
            subprocess.run([sys.executable, "-c", traced_setup],
                           env={"CAK_SETUP_BRANCH_INPUTS": str(branch)}, check=True)
            self.assertEqual((tools / "op-runtime.py").read_bytes(), runtime.read_bytes())
            self.assertEqual((tools / "direct/bin/op").read_bytes(), runtime.read_bytes())
            self.assertEqual((tools / "cloud-task-start.py").read_bytes(), launcher.read_bytes())
            subprocess.run([sys.executable, "-c", op_setup_for_fixture(tools)], env={}, check=True)
            main_runtime = ROOT.parents[1] / "enforcement/op_runtime.py"
            self.assertEqual((tools / "op-runtime.py").read_bytes(), main_runtime.read_bytes())

    def test_op_entrypoint_replaces_legacy_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            (tools / "bin").mkdir()
            (tools / "bin/op").symlink_to("../sysroot/usr/bin/op")
            subprocess.run(
                [sys.executable, "-c", op_setup_for_fixture(tools)], check=True
            )
            self.assertEqual((tools / "bin/op").readlink(), Path("../op-runtime.py"))

    def test_op_entrypoint_preserves_prior_path_on_compatibility_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            (tools / "bin").mkdir()
            (tools / "bin/op").symlink_to("../sysroot/usr/bin/op")
            result = subprocess.run(
                [sys.executable, "-c", op_setup_for_fixture(tools, probe_passes=False)],
                capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("stopped before changing", result.stderr)
            self.assertEqual((tools / "bin/op").readlink(), Path("../sysroot/usr/bin/op"))
            self.assertFalse((tools / "op-runtime.py").exists())

if __name__ == "__main__":
    unittest.main()
